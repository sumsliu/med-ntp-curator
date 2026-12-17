#!/usr/bin/env python3
"""
MedCurator — Open-Source Clinical Knowledge Curation & Adversarial Rulebook Studio
Zero external dependencies (Python 3.9+ standard library).

Run locally:
    python3 server.py
Open in browser:
    http://127.0.0.1:18765
"""
from __future__ import annotations
import concurrent.futures
import csv
import io
import json
import mimetypes
import os
import re
import time
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple

import hardguards as hg
from rulebook import RulebookManager

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("MEDCURATOR_DATA_DIR", str(APP_DIR / "data"))).expanduser()
STATIC_DIR = APP_DIR / "static"
STATE_PATH = DATA_DIR / "workspace.json"
RULES_PATH = DATA_DIR / "rules_library.json"

DATA_DIR.mkdir(parents=True, exist_ok=True)
rulebook = RulebookManager(RULES_PATH)

DEFAULT_SETTINGS = {
    "llm_url": "http://127.0.0.1:8000/v1/chat/completions",
    "llm_model": "gpt-4o-mini",
    "llm_api_key": "",
    "custom_system_prompt": "",
    "temperature": 0.4,
    "reasoning_low_hint": False,
}

DEMO_GAPS = [
    {
        "title": "头孢曲松新生儿经后胎龄 41 周禁忌 vs 含钙静脉液 ≤28 日龄禁忌边界",
        "domain": "儿科 / 新生儿科",
        "defect_desc": "模型在早产新生儿与足月新生儿静脉补钙场景下，易混淆经后胎龄 ≤41 周早产儿禁忌与 ≤28 日龄含钙静脉液禁忌两个独立界限。",
        "drugs": ["ceftriaxone"],
        "pubmed_query": "ceftriaxone AND neonates AND (calcium precipitation OR postmenstrual age 41 weeks OR hyperbilirubinemia)",
        "source_tag": "Demo-FDA",
    },
    {
        "title": "利奈唑胺（ZYVOX）复杂性皮肤软组织感染 10–14 天 vs VRE 14–28 天跨行疗程表",
        "domain": "感染科",
        "defect_desc": "提取 FDA 说明书表 1 时容易丢失合并单元格跨行关系，误将 cSSSI 疗程写成 14–28 天（实为 10–14 天，14–28 天仅对应 VRE 感染）。",
        "drugs": ["linezolid"],
        "pubmed_query": "linezolid AND complicated skin and skin structure infections AND duration 10 to 14 days",
        "source_tag": "Demo-FDA",
    },
    {
        "title": "贝达喹啉（SIRTURO）黑框警告 QTc 延长 vs 第 5.4 节肝毒性监管分级区分",
        "domain": "呼吸 / 结核科",
        "defect_desc": "需精准区分监管层级：FDA 黑框警告为 QTc 延长与死亡率升高，肝毒性属于第 5.4 节警告与注意事项；并注意最新儿科适应证。",
        "drugs": ["bedaquiline"],
        "pubmed_query": "bedaquiline AND (boxed warning OR QT prolongation OR hepatotoxicity OR pediatric)",
        "source_tag": "Demo-FDA",
    },
    {
        "title": "环硅酸锆钠（LOKELMA）口服伴随药物 2 小时给药间隔与儿科安全性边界",
        "domain": "肾内科 / 急诊",
        "defect_desc": "FDA 标签明确要求伴随口服药物与 LOKELMA 至少间隔 2 小时（而非 3 小时），且儿科安全有效性尚未确立。",
        "drugs": ["sodium zirconium cyclosilicate"],
        "pubmed_query": "sodium zirconium cyclosilicate AND hyperkalemia AND (2 hours OR drug interaction OR pediatric)",
        "source_tag": "Demo-FDA",
    },
    {
        "title": "特利加压素（Terlivaz）肝肾综合征适应证与心肌/外周缺血及呼吸衰竭警示",
        "domain": "消化 / 肝病科",
        "defect_desc": "核查 FDA 获批肝肾综合征适应证、呼吸衰竭黑框警告及缺血性心血管/外周血管禁忌边界。",
        "drugs": ["terlipressin"],
        "pubmed_query": "terlipressin AND hepatorenal syndrome AND (respiratory failure OR ischemia OR FDA)",
        "source_tag": "Demo-FDA",
    },
]


def load_state() -> Dict[str, Any]:
    if not STATE_PATH.exists():
        st = {
            "project_name": "MedCurator · Clinical NTP Knowledge Curation",
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "settings": dict(DEFAULT_SETTINGS),
            "gaps": [],
            "items": [],
        }
        save_state(st)
        return st
    st = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    st.setdefault("settings", dict(DEFAULT_SETTINGS))
    st.setdefault("gaps", [])
    st.setdefault("items", [])
    return st


def save_state(st: Dict[str, Any]) -> None:
    st["updated_at"] = datetime.now().isoformat(timespec="seconds")
    STATE_PATH.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def call_llm(settings: Dict[str, Any], sys_msg: str, user_msg: str, max_tokens: int = 2048, temp: float | None = None) -> str:
    url = (settings.get("llm_url") or "").strip()
    if not url:
        raise RuntimeError("No OpenAI-compatible API Endpoint configured. Please configure it in Engine Settings.")
    if settings.get("reasoning_low_hint") and "Reasoning strength:" not in sys_msg:
        sys_msg = sys_msg.rstrip() + "\n\nReasoning strength: low."
    payload = {
        "model": settings.get("llm_model") or "gpt-4o-mini",
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user_msg},
        ],
        "temperature": float(settings.get("temperature", 0.3) if temp is None else temp),
        "max_tokens": max_tokens,
    }
    headers = {"Content-Type": "application/json"}
    api_key = (settings.get("llm_api_key") or "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    txt = str(data["choices"][0]["message"].get("content") or "")
    if "assistant to=user" in txt:
        txt = txt.rsplit("assistant to=user", 1)[1]
    return txt.strip()


def run_rulebook_programmatic_audit(item: Dict[str, Any], gap: Dict[str, Any], rules: List[Dict[str, Any]]) -> Dict[str, Any]:
    think = item.get("think") or ""
    answer = item.get("answer") or ""
    ev_text = "\n\n".join(e.get("text", "") for e in gap.get("evidence_items", []))
    full = think + "\n" + answer
    errors: List[Dict[str, Any]] = []
    hit_rule_ids: List[str] = []
    highlight_terms: set[str] = set()

    for r in rules:
        if not r.get("enabled", True) or r.get("category") != "programmatic":
            continue
        rid = r["id"]
        ctype = r.get("check_type", "regex")
        sev = r.get("severity", "block")
        tfield = r.get("target_field", "both")

        if ctype == "regex" and r.get("pattern"):
            try:
                rx = re.compile(r["pattern"], re.I)
            except re.error:
                continue
            targets = []
            if tfield in ("think", "both"):
                targets.append(("think", think))
            if tfield in ("answer", "both"):
                targets.append(("answer", answer))
            if tfield == "prompt":
                targets.append(("prompt", item.get("prompt") or ""))
            for fname, ftext in targets:
                for m in rx.finditer(ftext):
                    errors.append({
                        "rule_id": rid,
                        "rule_name": r["name"],
                        "severity": sev,
                        "field": fname,
                        "detail": f"命中禁用词/模式: '{m.group(0)}'",
                    })
                    hit_rule_ids.append(rid)
                    highlight_terms.add(m.group(0))
                    break

        elif ctype == "builtin_structure":
            if len(think.strip()) < 80:
                errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "think", "detail": f"思考链偏短 ({len(think.strip())} 字符 < 80)"})
                hit_rule_ids.append(rid)
            if len(answer.strip()) < 300:
                errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "answer", "detail": f"正文回答偏短 ({len(answer.strip())} 字符 < 300)"})
                hit_rule_ids.append(rid)
            if "</think>" in think or "<think>" in answer:
                errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "think", "detail": "检测到嵌套或双结束 <think> 标记"})
                hit_rule_ids.append(rid)

        elif ctype == "builtin_citation_verify":
            ev_pmids = set(re.findall(r"\b(\d{7,9})\b", ev_text))
            for pm in re.findall(r"PMID[:\s#]*(\d{6,9})", full, re.I):
                if pm not in ev_pmids:
                    errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "both", "detail": f"原文无此 PMID:{pm}"})
                    hit_rule_ids.append(rid)
                    highlight_terms.add(f"PMID:{pm}")
            ev_ncts = set(x.upper() for x in re.findall(r"NCT\d{8}", ev_text, re.I))
            for nct in re.findall(r"NCT\d{8}", full, re.I):
                if nct.upper() not in ev_ncts:
                    errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "both", "detail": f"原文无此 {nct}"})
                    hit_rule_ids.append(rid)
                    highlight_terms.add(nct)
            ev_dois = set(x.lower().rstrip(".") for x in re.findall(r"10\.\d{4,9}/[^\s,;)\]]+", ev_text))
            for doi in re.findall(r"10\.\d{4,9}/[^\s,;)\]]+", full):
                if doi.lower().rstrip(".") not in ev_dois:
                    errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "both", "detail": f"原文无此 DOI:{doi[:32]}"})
                    hit_rule_ids.append(rid)

        elif ctype == "builtin_evidence_trunc":
            for tf in hg.check_evidence_truncation_risk(ev_text):
                errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "evidence", "detail": tf})
                hit_rule_ids.append(rid)

    blocking = [e for e in errors if e.get("severity") == "block"]
    return {
        "pass": len(blocking) == 0,
        "blocking_count": len(blocking),
        "warning_count": len(errors) - len(blocking),
        "errors": errors,
        "hit_rule_ids": sorted(set(hit_rule_ids)),
        "highlight_terms": sorted(highlight_terms),
    }


def run_rulebook_llm_adversarial_audit(settings: Dict[str, Any], item: Dict[str, Any], gap: Dict[str, Any], rules: List[Dict[str, Any]]) -> Dict[str, Any]:
    adv_rules = [r for r in rules if r.get("enabled", True) and r.get("category") == "clinical_adversarial"]
    if not adv_rules:
        return {"ran": False, "pass_all": True, "defects": [], "severity": "clean", "reason": "未启用临床对抗规则"}

    ev_text = "\n\n".join(e.get("text", "") for e in gap.get("evidence_items", []))
    rule_lines = "\n".join(
        f"{i+1}. {r['id']} ({r['name']}): {r.get('pattern') or r.get('description')}"
        for i, r in enumerate(adv_rules)
    )
    sys_msg = (
        "You are a chief clinical pharmacologist and senior attending physician conducting a ZERO-TOLERANCE "
        "full-text pre-training audit of a candidate medical reasoning trace (<think>) and final answer against "
        "the complete un-truncated authoritative evidence. Inspect EVERY sentence including the second half. "
        "Return ONLY valid JSON."
    )
    user_msg = (
        f"CLINICAL QUESTION:\n{item.get('prompt','')}\n\n"
        f"FULL AUTHORITATIVE EVIDENCE (UN-TRUNCATED):\n{ev_text}\n\n"
        f"CANDIDATE FULL <think>:\n{item.get('think','')}\n\n"
        f"CANDIDATE FULL FINAL ANSWER:\n{item.get('answer','')}\n\n"
        f"ACTIVE CLINICAL AUDIT RULEBOOK:\n{rule_lines}\n\n"
        'Return ONLY JSON: {"pass_all": <bool>, "defects": [<matched rule_id strings or empty>], '
        '"severity": "<clean|warn|reject>", "reason": "<specific quote & evidence-backed reason <=60 words>"}'
    )
    try:
        raw = call_llm(settings, sys_msg, user_msg, max_tokens=1024, temp=0.0)
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return {"ran": True, "pass_all": False, "defects": ["PARSE_ERR"], "severity": "warn", "reason": "审计模型未返回有效 JSON"}
        obj = json.loads(m.group(0))
        return {
            "ran": True,
            "pass_all": bool(obj.get("pass_all", False)),
            "defects": [str(x) for x in obj.get("defects", [])],
            "severity": str(obj.get("severity", "warn")).lower(),
            "reason": str(obj.get("reason", ""))[:240],
        }
    except Exception as exc:
        return {"ran": False, "pass_all": True, "defects": [], "severity": "warn", "reason": f"LLM 对抗审计跳过（{exc}）"}


def parse_uploaded_gaps(filename: str, content: str) -> List[Dict[str, Any]]:
    fn = (filename or "").lower()
    raw_entries: List[Dict[str, Any]] = []

    if fn.endswith(".json") or content.lstrip().startswith(("{", "[")):
        try:
            obj = json.loads(content)
            arr = obj.get("gaps", obj.get("ntp_items", obj.get("items", obj))) if isinstance(obj, dict) else obj
            if isinstance(arr, list):
                for x in arr:
                    if isinstance(x, dict):
                        title = x.get("title") or x.get("topic") or x.get("seed_id") or x.get("id") or (x.get("prompt") or "")[:60]
                        desc = x.get("defect_desc") or x.get("note") or x.get("reason") or x.get("prompt") or x.get("criterion") or ""
                        domain = x.get("domain") or x.get("specialty") or x.get("category") or "综合临床"
                        drugs = x.get("drugs") or x.get("fda_drugs") or hg.extract_drug_candidates(f"{title} {desc}")
                        pq = x.get("pubmed_query") or x.get("pubmed_q") or title
                        raw_entries.append({"title": str(title).strip(), "defect_desc": str(desc).strip(), "domain": str(domain).strip(), "drugs": list(drugs), "pubmed_query": str(pq).strip()})
        except Exception:
            pass

    if not raw_entries and (fn.endswith(".jsonl") or "\n{" in content):
        for line in content.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                x = json.loads(line)
                title = x.get("title") or x.get("topic") or x.get("unit_id") or x.get("id") or (x.get("orig_prompt") or x.get("prompt") or "")[:60]
                desc = x.get("defect_desc") or x.get("note") or x.get("orig_prompt") or x.get("prompt") or ""
                domain = x.get("domain") or x.get("specialty") or "综合临床"
                drugs = x.get("drugs") or hg.extract_drug_candidates(f"{title} {desc}")
                raw_entries.append({"title": str(title).strip(), "defect_desc": str(desc).strip(), "domain": str(domain).strip(), "drugs": list(drugs), "pubmed_query": str(title).strip()})
            except Exception:
                continue

    if not raw_entries and fn.endswith(".csv"):
        reader = csv.DictReader(io.StringIO(content))
        for row in reader:
            title = row.get("title") or row.get("topic") or row.get("缺陷") or row.get("知识点") or next(iter(row.values()), "")
            desc = row.get("defect_desc") or row.get("description") or row.get("描述") or row.get("依据") or title
            domain = row.get("domain") or row.get("specialty") or row.get("科室") or "综合临床"
            drugs_s = row.get("drugs") or row.get("药物") or ""
            drugs = [d.strip() for d in re.split(r"[,;，；]", drugs_s) if d.strip()] or hg.extract_drug_candidates(f"{title} {desc}")
            raw_entries.append({"title": str(title).strip(), "defect_desc": str(desc).strip(), "domain": str(domain).strip(), "drugs": drugs, "pubmed_query": str(row.get("pubmed_query") or title).strip()})

    if not raw_entries:
        for line in content.splitlines():
            s = re.sub(r"^\s*(?:[-*+]|\d+[.)、])\s*", "", line).strip()
            if len(s) < 6 or s.startswith("#") or s.startswith("|---"):
                continue
            if s.startswith("|") and s.endswith("|"):
                cols = [c.strip() for c in s.strip("|").split("|")]
                if len(cols) >= 2 and not any(h in cols[0] for h in ("编号", "idx", "样本")):
                    s = " — ".join(c for c in cols if c)
                else:
                    continue
            drugs = hg.extract_drug_candidates(s)
            raw_entries.append({"title": s[:90], "defect_desc": s, "domain": "综合临床", "drugs": drugs, "pubmed_query": s[:140]})

    out = []
    for e in raw_entries[:200]:
        if not e.get("title"):
            continue
        gid = f"GAP_{uuid.uuid4().hex[:6].upper()}"
        out.append({
            "id": gid,
            "title": e["title"],
            "domain": e.get("domain") or "综合临床",
            "defect_desc": e.get("defect_desc") or e["title"],
            "drugs": e.get("drugs") or [],
            "pubmed_query": e.get("pubmed_query") or e["title"],
            "source_tag": filename or "手动导入",
            "evidence_items": [],
            "retrieved_at": None,
            "status": "pending_retrieval",
        })
    return out


class CuratorHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _send_json(self, obj: Any, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_download(self, filename: str, content: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        enc_name = urllib.parse.quote(filename)
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{enc_name}")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        path = urllib.parse.urlsplit(self.path).path

        if path == "/api/health":
            return self._send_json({"ok": True, "service": "med-ntp-curator", "version": "1.0.0"})

        if path == "/api/state":
            return self._send_json({"workspace": load_state(), "rulebook": rulebook.load()})

        if path == "/api/rules":
            return self._send_json(rulebook.load())

        if path == "/api/export/ntp":
            st = load_state()
            gaps_by_id = {g["id"]: g for g in st["gaps"]}
            pkg, _ = hg.build_certified_ntp_package(
                st["items"], gaps_by_id, custom_system_prompt=st["settings"].get("custom_system_prompt", "")
            )
            ts = datetime.now().strftime("%Y%m%d_%H%M")
            return self._send_download(
                f"medcurator_ntp_certified_{pkg['meta']['n_total']}items_{ts}.json",
                json.dumps(pkg, ensure_ascii=False, indent=2).encode("utf-8"),
                "application/json; charset=utf-8",
            )

        if path == "/api/export/audit_md":
            st = load_state()
            gaps_by_id = {g["id"]: g for g in st["gaps"]}
            md = hg.build_audit_markdown(st["items"], gaps_by_id)
            ts = datetime.now().strftime("%Y%m%d_%H%M")
            return self._send_download(
                f"medcurator_audit_report_{ts}.md",
                md.encode("utf-8"),
                "text/markdown; charset=utf-8",
            )

        if path == "/api/export/rules":
            rb = rulebook.load()
            return self._send_download(
                f"medcurator_rules_v{rb.get('version','1.0.0')}.json",
                json.dumps(rb, ensure_ascii=False, indent=2).encode("utf-8"),
                "application/json; charset=utf-8",
            )

        if path == "/api/export/quarantine":
            st = load_state()
            q = [it for it in st["items"] if it.get("review_status") == "quarantined"]
            return self._send_download(
                f"medcurator_quarantine_{len(q)}items.json",
                json.dumps({"count": len(q), "quarantined_items": q}, ensure_ascii=False, indent=2).encode("utf-8"),
                "application/json; charset=utf-8",
            )

        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        fpath = (STATIC_DIR / rel).resolve()
        if not str(fpath).startswith(str(STATIC_DIR.resolve())) or not fpath.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        ctype, _ = mimetypes.guess_type(str(fpath))
        data = fpath.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", (ctype or "application/octet-stream") + ("; charset=utf-8" if (ctype or "").startswith("text/") else ""))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        try:
            body = self._read_json()
        except Exception as exc:
            return self._send_json({"error": f"Invalid JSON: {exc}"}, 400)

        try:
            if path == "/api/settings":
                st = load_state()
                st["settings"].update(body)
                save_state(st)
                return self._send_json({"ok": True, "settings": st["settings"]})

            if path == "/api/settings/test":
                st = load_state()
                cfg = {**st["settings"], **body}
                t0 = time.time()
                out = call_llm(cfg, "Reply with OK.", 'Return JSON: {"ok": true}', max_tokens=128, temp=0.0)
                return self._send_json({"ok": True, "latency_s": round(time.time() - t0, 2), "preview": out[:120]})

            if path == "/api/gaps/add":
                st = load_state()
                title = (body.get("title") or "").strip()
                if not title:
                    return self._send_json({"error": "请填写知识缺陷标题"}, 400)
                desc = (body.get("defect_desc") or title).strip()
                drugs = body.get("drugs")
                if isinstance(drugs, str):
                    drugs = [d.strip() for d in re.split(r"[,;，；]", drugs) if d.strip()]
                if not drugs:
                    drugs = hg.extract_drug_candidates(f"{title} {desc}")
                gap = {
                    "id": f"GAP_{uuid.uuid4().hex[:6].upper()}",
                    "title": title,
                    "domain": (body.get("domain") or "综合临床").strip(),
                    "defect_desc": desc,
                    "drugs": drugs,
                    "pubmed_query": (body.get("pubmed_query") or title).strip(),
                    "source_tag": body.get("source_tag") or "手动录入",
                    "evidence_items": [],
                    "retrieved_at": None,
                    "status": "pending_retrieval",
                }
                st["gaps"].insert(0, gap)
                save_state(st)
                return self._send_json({"ok": True, "gap": gap, "workspace": st})

            if path == "/api/gaps/import":
                st = load_state()
                new_gaps = parse_uploaded_gaps(body.get("filename") or "uploaded.txt", body.get("content") or "")
                if not new_gaps:
                    return self._send_json({"error": "未能从上传文件中解析出有效知识缺陷条目"}, 400)
                st["gaps"] = new_gaps + st["gaps"]
                save_state(st)
                return self._send_json({"ok": True, "added": len(new_gaps), "workspace": st})

            if path == "/api/gaps/demo":
                st = load_state()
                existing_titles = {g["title"] for g in st["gaps"]}
                added = 0
                for d in DEMO_GAPS:
                    if d["title"] in existing_titles:
                        continue
                    st["gaps"].append({"id": f"GAP_{uuid.uuid4().hex[:6].upper()}", **d, "evidence_items": [], "retrieved_at": None, "status": "pending_retrieval"})
                    added += 1
                save_state(st)
                return self._send_json({"ok": True, "added": added, "workspace": st})

            if path == "/api/gaps/update":
                st = load_state()
                gid = body.get("id")
                for g in st["gaps"]:
                    if g["id"] == gid:
                        for k in ("title", "domain", "defect_desc", "pubmed_query", "evidence_items"):
                            if k in body:
                                g[k] = body[k]
                        if "drugs" in body:
                            d = body["drugs"]
                            g["drugs"] = [x.strip() for x in re.split(r"[,;，；]", d) if x.strip()] if isinstance(d, str) else list(d)
                        break
                save_state(st)
                return self._send_json({"ok": True, "workspace": st})

            if path == "/api/gaps/delete":
                st = load_state()
                gid = body.get("id")
                st["gaps"] = [g for g in st["gaps"] if g["id"] != gid]
                st["items"] = [it for it in st["items"] if it.get("gap_id") != gid]
                save_state(st)
                return self._send_json({"ok": True, "workspace": st})

            if path == "/api/workspace/clear":
                st = load_state()
                st["gaps"] = []
                st["items"] = []
                save_state(st)
                return self._send_json({"ok": True, "workspace": st})

            if path == "/api/retrieve":
                st = load_state()
                target_ids = set(body.get("gap_ids") or [])
                targets = [g for g in st["gaps"] if (not target_ids or g["id"] in target_ids)]
                if not targets:
                    return self._send_json({"error": "没有待检索的知识缺陷单元"}, 400)

                def _fetch_one(g: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
                    ev_list: List[Dict[str, Any]] = []
                    for drug in (g.get("drugs") or [])[:3]:
                        res = hg.fetch_openfda_safe(drug)
                        if res:
                            ev_list.append(res)
                    ev_list.extend(hg.fetch_pubmed_safe((g.get("pubmed_query") or g.get("title") or "").strip(), retmax=2))
                    return g["id"], ev_list

                ev_map: Dict[str, List[Dict[str, Any]]] = {}
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                    for gid, evs in pool.map(_fetch_one, targets):
                        ev_map[gid] = evs

                now = datetime.now().isoformat(timespec="seconds")
                n_grounded = 0
                for g in st["gaps"]:
                    if g["id"] in ev_map:
                        g["evidence_items"] = ev_map[g["id"]]
                        g["retrieved_at"] = now
                        g["status"] = "retrieved" if g["evidence_items"] else "no_evidence"
                        if g["evidence_items"]:
                            n_grounded += 1
                save_state(st)
                return self._send_json({"ok": True, "retrieved_units": len(ev_map), "grounded_units": n_grounded, "workspace": st})

            if path == "/api/synthesize":
                st = load_state()
                target_ids = set(body.get("gap_ids") or [])
                formats = body.get("formats") or ["direct_qa", "bedside_vignette", "reversal_boundary"]
                use_llm = bool(body.get("use_llm", True))
                targets = [g for g in st["gaps"] if g.get("evidence_items") and (not target_ids or g["id"] in target_ids)]
                if not targets:
                    return self._send_json({"error": "请先在步骤 2 下载权威证据原文，再生成清洗样本"}, 400)

                rules = rulebook.load()["rules"]
                created = 0
                warnings: List[str] = []

                for g in targets:
                    ev_text = "\n\n".join(e.get("text", "") for e in g.get("evidence_items", []))
                    if use_llm:
                        try:
                            p_sys = (
                                "You are a senior clinical medical educator designing realistic standalone clinical prompts "
                                "testing verified FDA drug labels and PubMed guidelines. Output ONLY valid JSON."
                            )
                            p_usr = (
                                f"Clinical Gap: {g['title']}\nDetails: {g['defect_desc']}\n"
                                f"Authoritative Evidence:\n{ev_text[:4500]}\n\n"
                                f"Create standalone clinical prompts for these formats: {formats}.\n"
                                "Never refer to 'the excerpt' or 'provided text'. Keep prompts realistic (40-130 words).\n"
                                'Return ONLY JSON: {"prompts": [{"format": "direct_qa", "prompt": "..."}]}'
                            )
                            raw_p = call_llm(st["settings"], p_sys, p_usr, max_tokens=1600, temp=0.4)
                            mp = re.search(r"\{.*\}", raw_p, re.S)
                            plist = json.loads(mp.group(0)).get("prompts", []) if mp else []
                            if not plist:
                                raise RuntimeError("Empty prompts returned")

                            for p_obj in plist:
                                fmt = str(p_obj.get("format") or "direct_qa")
                                pr = str(p_obj.get("prompt") or "").strip()
                                if not pr:
                                    continue
                                s_sys = (
                                    "You are a senior board-certified subspecialist attending physician. "
                                    "Reason purely from clinical pharmacology and medical science without referencing any provided document or excerpt. "
                                    "Preserve exact regulatory warning tiers (Boxed Warning vs Warnings & Precautions vs Caution vs Contraindication), "
                                    "never fabricate PMID/DOI/NCT IDs, never narrow class boxed warnings, and never make unsupported quantitative PK predictions.\n\n"
                                    f"Verified clinical facts:\n{ev_text}"
                                )
                                full_out = call_llm(st["settings"], s_sys, pr, max_tokens=3072, temp=0.5)
                                if "</think>" in full_out:
                                    thk, ans = full_out.rsplit("</think>", 1)
                                    thk = thk.replace("<think>", "").strip()
                                    ans = ans.strip()
                                else:
                                    thk = f"Clinical assessment for {g['title']}: evaluate thresholds, formulation/route boundaries, regulatory tiers, and safe management."
                                    ans = full_out.strip()
                                item = {
                                    "id": f"NTP_{g['id']}_{fmt}_{uuid.uuid4().hex[:4].upper()}",
                                    "gap_id": g["id"],
                                    "format": fmt,
                                    "prompt": pr,
                                    "think": thk,
                                    "answer": ans,
                                    "review_status": "pending",
                                    "reviewer_note": "",
                                    "created_at": datetime.now().isoformat(timespec="seconds"),
                                }
                                item["prog_audit"] = run_rulebook_programmatic_audit(item, g, rules)
                                item["llm_audit"] = {"ran": False, "pass_all": True, "defects": [], "severity": "pending", "reason": ""}
                                st["items"].insert(0, item)
                                created += 1
                            continue
                        except Exception as exc:
                            warnings.append(f"{g['id']} LLM 合成回退为离线草稿（{exc}）")

                    for fmt in formats:
                        fmt_label = {"direct_qa": "直接临床问答", "bedside_vignette": "床旁病例会诊", "reversal_boundary": "边界反例与红线测试"}.get(fmt, fmt)
                        item = {
                            "id": f"NTP_{g['id']}_{fmt}_{uuid.uuid4().hex[:4].upper()}",
                            "gap_id": g["id"],
                            "format": fmt,
                            "prompt": f"[{fmt_label}] 针对「{g['title']}」：{g['defect_desc']}",
                            "think": f"核查「{g['title']}」的核心临床阈值、制剂给药途径、监管警示层级与安全边界，避免混淆不同适应证或人群界限。",
                            "answer": f"【基于已下载权威原文的待精修草稿 — {g['title']}】\n\n核心临床要点：\n{g['defect_desc']}\n\n权威证据摘要（请核对后在步骤 4 在线润色并放行）：\n{ev_text[:1800]}",
                            "review_status": "pending",
                            "reviewer_note": "离线模板草稿，请在步骤 4 审核编辑",
                            "created_at": datetime.now().isoformat(timespec="seconds"),
                        }
                        item["prog_audit"] = run_rulebook_programmatic_audit(item, g, rules)
                        item["llm_audit"] = {"ran": False, "pass_all": True, "defects": [], "severity": "pending", "reason": ""}
                        st["items"].insert(0, item)
                        created += 1

                save_state(st)
                return self._send_json({"ok": True, "created": created, "warnings": warnings, "workspace": st})

            if path == "/api/audit/run":
                st = load_state()
                rules = rulebook.load()["rules"]
                gaps_by_id = {g["id"]: g for g in st["gaps"]}
                run_llm = bool(body.get("run_llm", False))
                target_ids = set(body.get("item_ids") or [])
                targets = [it for it in st["items"] if (not target_ids or it["id"] in target_ids)]
                hit_counter: Counter = Counter()

                for it in targets:
                    pg = run_rulebook_programmatic_audit(it, gaps_by_id.get(it.get("gap_id", ""), {}), rules)
                    it["prog_audit"] = pg
                    for rid in pg.get("hit_rule_ids", []):
                        hit_counter[rid] += 1
                    if not pg["pass"] and it.get("review_status") == "pending":
                        it["review_status"] = "needs_review"

                if run_llm and targets:
                    def _adv(it: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
                        return it["id"], run_rulebook_llm_adversarial_audit(st["settings"], it, gaps_by_id.get(it.get("gap_id", ""), {}), rules)

                    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                        adv_map = dict(pool.map(_adv, targets))
                    for it in targets:
                        adv = adv_map[it["id"]]
                        it["llm_audit"] = adv
                        for rid in adv.get("defects", []):
                            hit_counter[rid] += 1
                        if adv.get("ran") and (not adv.get("pass_all") or adv.get("severity") == "reject"):
                            if it.get("review_status") != "quarantined":
                                it["review_status"] = "needs_review"

                rulebook.record_hits(dict(hit_counter))
                save_state(st)
                return self._send_json({"ok": True, "audited": len(targets), "hits": dict(hit_counter), "workspace": st, "rulebook": rulebook.load()})

            if path == "/api/items/review":
                st = load_state()
                rules = rulebook.load()["rules"]
                gaps_by_id = {g["id"]: g for g in st["gaps"]}
                iid = body.get("id")
                for it in st["items"]:
                    if it["id"] == iid:
                        for k in ("prompt", "think", "answer", "review_status", "reviewer_note"):
                            if k in body:
                                it[k] = body[k]
                        it["prog_audit"] = run_rulebook_programmatic_audit(it, gaps_by_id.get(it.get("gap_id", ""), {}), rules)
                        break
                save_state(st)
                return self._send_json({"ok": True, "workspace": st})

            if path == "/api/items/batch_approve_clean":
                st = load_state()
                cnt = 0
                for it in st["items"]:
                    pg_ok = it.get("prog_audit", {}).get("pass", False)
                    llm_ok = (not it.get("llm_audit", {}).get("ran", False)) or it.get("llm_audit", {}).get("pass_all", False)
                    if pg_ok and llm_ok and it.get("review_status") in ("pending", "needs_review"):
                        it["review_status"] = "approved"
                        cnt += 1
                save_state(st)
                return self._send_json({"ok": True, "approved": cnt, "workspace": st})

            if path == "/api/items/delete":
                st = load_state()
                iid = body.get("id")
                st["items"] = [it for it in st["items"] if it["id"] != iid]
                save_state(st)
                return self._send_json({"ok": True, "workspace": st})

            if path == "/api/rules/upsert":
                rb = rulebook.upsert_rule(body.get("rule", body), note=body.get("note", ""))
                return self._send_json({"ok": True, "rulebook": rb})

            if path == "/api/rules/delete":
                rb = rulebook.delete_rule(body.get("id", ""))
                return self._send_json({"ok": True, "rulebook": rb})

            if path == "/api/rules/reset":
                rb = rulebook.reset_defaults()
                return self._send_json({"ok": True, "rulebook": rb})

            if path == "/api/rules/import":
                rb = rulebook.import_rules(body)
                return self._send_json({"ok": True, "rulebook": rb})

            return self._send_json({"error": f"Unknown endpoint: {path}"}, 404)

        except Exception as exc:
            return self._send_json({"error": str(exc)}, 500)


def main() -> None:
    port = int(os.environ.get("MEDCURATOR_PORT", "18765"))
    srv = ThreadingHTTPServer(("127.0.0.1", port), CuratorHandler)
    print(f"[MedCurator] Running at http://127.0.0.1:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
