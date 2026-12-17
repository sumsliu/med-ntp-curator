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
import ipaddress
import json
import mimetypes
import os
import re
import time
import threading
import urllib.error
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
        return st
    st = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    st.setdefault("settings", dict(DEFAULT_SETTINGS))
    st.setdefault("gaps", [])
    st.setdefault("items", [])
    return st


def save_state(st: Dict[str, Any]) -> None:
    st["updated_at"] = datetime.now().isoformat(timespec="seconds")
    temp = STATE_PATH.with_suffix(".tmp")
    temp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(STATE_PATH)


# A request may spend time fetching or generating. Never overwrite a later withdrawal.
WRITE_LOCK = threading.Lock()


def workspace_view(state):
    """Compute eligibility without migrating or silently approving old records."""
    gaps = {g["id"]: g for g in state["gaps"]}
    items = []
    for it in state["items"]:
        gap = gaps.get(it.get("gap_id"), {})
        issue = hg.source_issue(it, gap)
        eligible = hg.exportable(it, gap)
        status = it.get("review_status", "pending")
        if status != "quarantined" and (issue or (status == "approved" and not eligible)):
            status = "needs_review"
        items.append(dict(it, source_issue=issue, exportable=eligible, review_status=status))
    return dict(state, items=items, generation_target=generation_target(state['settings']))


def valid_source_url(url: str) -> bool:
    """Validate links without resolving hostnames or fetching a document."""
    if re.search(r'[\s\x00-\x1f\x7f\\<>"\x27]|%(?![0-9a-f]{2})|%(?:0[0-9a-f]|1[0-9a-f]|7f)', url, re.I):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname
        if (parsed.scheme not in ("https", "http") or not host or parsed.username is not None
                or "%" in parsed.netloc or parsed.port == 0 or parsed.netloc.endswith(":")):
            return False
        if ":" in host:
            ipaddress.IPv6Address(host)
            return bool(re.fullmatch(r"\[[0-9a-f:.]+\](?::[0-9]+)?", parsed.netloc, re.I))
        if "[" in parsed.netloc or "]" in parsed.netloc:
            return False
        name = host.encode("idna").decode("ascii").removesuffix(".")
        if re.fullmatch(r"[0-9.]+", name):
            ipaddress.IPv4Address(name)
        return len(name) <= 253 and all(
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
            for part in name.split("."))
    except ValueError:
        return False


def manual_source(body):
    fields = {}
    for key, label, limit in (("title", "标题", 240), ("url", "链接", 2048),
                              ("section", "章节", 160), ("version", "版本", 100),
                              ("text", "摘录", 2000)):
        value = body.get(key, "")
        if not isinstance(value, str) or len(value.strip()) > limit or "\x00" in value:
            raise ValueError(f"{label}格式不正确或超过 {limit} 字符")
        fields[key] = value.strip()
        if not fields[key] and key not in ("section", "version"):
            raise ValueError(f"请填写{label}")
    if not (fields["section"] or fields["version"]):
        raise ValueError("章节与版本至少填写一项")
    if not valid_source_url(fields["url"]):
        raise ValueError("请检查 HTTP(S) 链接的主机名、端口和编码，勿含凭据或空格")
    return dict(fields, source_type="Manual", content_type="manual_excerpt", selection="pending",
                manual_id=uuid.uuid4().hex, recorded_at=datetime.now().isoformat(timespec="seconds"))


def update_sources(gap, entries):
    before = hg.evidence_refs(gap)
    gap["evidence_items"] = entries
    if before != hg.evidence_refs(gap):
        # Even a later re-selection of the same text must not revive an old approval.
        gap["evidence_revision"] = uuid.uuid4().hex


def generation_target(settings):
    """Display the configured destination without credentials or query values."""
    url = (settings.get("llm_url") or "").strip()
    if not valid_source_url(url):
        return None
    parts = urllib.parse.urlsplit(url)
    endpoint = parts._replace(query="", fragment="").geturl()
    model = settings.get("llm_model") or DEFAULT_SETTINGS["llm_model"]
    return {"endpoint": endpoint + ("?…" if parts.query else ""), "model": model,
            "id": hg.digest([url, model])}


class EmptyModelResponse(ValueError):
    pass


def require_model_text(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        raise EmptyModelResponse()
    if not isinstance(value, str):
        raise ValueError("Unexpected response type")
    return value.strip()


def engine_error(exc):
    # Do not echo URLs, response bodies, prompts or API keys in generation errors.
    if isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
        return "引擎请求超时", 504
    if isinstance(exc, urllib.error.HTTPError):
        return f"引擎返回 HTTP {exc.code}", 502
    if isinstance(exc, EmptyModelResponse):
        return "引擎返回空内容", 502
    if isinstance(exc, OSError):
        return "无法连接生成引擎", 502
    return "引擎响应格式不兼容", 502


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
        data = json.loads(require_model_text(resp.read().decode("utf-8")))
    ch0 = data["choices"][0]
    if ch0.get("finish_reason") not in (None, "stop"):
        raise ValueError(f"Truncated model response: finish_reason={ch0.get('finish_reason')}")
    raw_txt = require_model_text(ch0["message"].get("content"))
    txt, ch_err = hg.extract_user_channel(raw_txt)
    if ch_err or not txt:
        raise EmptyModelResponse()
    return require_model_text(txt)


def run_rulebook_programmatic_audit(item: Dict[str, Any], gap: Dict[str, Any], rules: List[Dict[str, Any]]) -> Dict[str, Any]:
    think = item.get("think") or ""
    answer = item.get("answer") or ""
    # Keep the original text lengths for the truncation guard.
    ev_text = "\n\n".join(e["text"] for e in hg.selected_evidence(gap))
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
                    errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "both", "detail": f"已选材料中未找到 PMID:{pm}"})
                    hit_rule_ids.append(rid)
                    highlight_terms.add(f"PMID:{pm}")
            ev_ncts = set(x.upper() for x in re.findall(r"NCT\d{8}", ev_text, re.I))
            for nct in re.findall(r"NCT\d{8}", full, re.I):
                if nct.upper() not in ev_ncts:
                    errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "both", "detail": f"已选材料中未找到 {nct}"})
                    hit_rule_ids.append(rid)
                    highlight_terms.add(nct)
            ev_dois = set(x.lower().rstrip(".") for x in re.findall(r"10\.\d{4,9}/[^\s,;)\]]+", ev_text))
            for doi in re.findall(r"10\.\d{4,9}/[^\s,;)\]]+", full):
                if doi.lower().rstrip(".") not in ev_dois:
                    errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "both", "detail": f"已选材料中未找到 DOI:{doi[:32]}"})
                    hit_rule_ids.append(rid)

        elif ctype == "builtin_evidence_trunc":
            for tf in hg.check_evidence_truncation_risk(ev_text):
                errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "evidence", "detail": tf})
                hit_rule_ids.append(rid)

        elif ctype == "builtin_electrolyte_math":
            for msg in hg.check_electrolyte_valence_math((item.get("prompt") or "") + "\n" + full):
                errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "both", "detail": msg})
                hit_rule_ids.append(rid)

        elif ctype == "builtin_dose_freq_math":
            for msg in hg.check_dose_frequency_range_math(full):
                errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "both", "detail": msg})
                hit_rule_ids.append(rid)

        elif ctype == "builtin_percent_reduction_math":
            for msg in hg.check_percent_reduction_math(full, evidence_text=ev_text):
                errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "both", "detail": msg})
                hit_rule_ids.append(rid)

        elif ctype == "builtin_no_dynamic_contact":
            for msg in hg.check_dynamic_contact_numbers((item.get("prompt") or "") + "\n" + full):
                errors.append({"rule_id": rid, "rule_name": r["name"], "severity": sev, "field": "both", "detail": msg})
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
        return {"ran": False, "pass_all": False, "defects": [], "severity": "pending", "reason": "未启用临床对抗规则"}

    ev_text = hg.evidence_text(gap)
    if not ev_text:
        return {"ran": False, "pass_all": False, "defects": [], "severity": "pending", "reason": "无已选用材料，未调用模型"}
    rule_lines = "\n".join(
        f"{i+1}. {r['id']} ({r['name']}): {r.get('pattern') or r.get('description')}"
        for i, r in enumerate(adv_rules)
    )
    sys_msg = (
        "You are a chief clinical pharmacologist and senior attending physician conducting a ZERO-TOLERANCE "
        "pre-training audit of a candidate medical reasoning trace (<think>) and final answer against "
        "selected abstracts, label excerpts or manual excerpts. Flag unsupported claims and insufficient evidence. "
        "Do not assume full-text verification or clinical approval. "
        "Return ONLY valid JSON."
    )
    user_msg = (
        f"CLINICAL QUESTION:\n{item.get('prompt','')}\n\n"
        f"SELECTED MATERIAL:\n{ev_text}\n\n"
        f"CANDIDATE FULL <think>:\n{item.get('think','')}\n\n"
        f"CANDIDATE FULL FINAL ANSWER:\n{item.get('answer','')}\n\n"
        f"ACTIVE CLINICAL AUDIT RULEBOOK:\n{rule_lines}\n\n"
        'Return ONLY JSON: {"pass_all": <bool>, "defects": [<matched rule_id strings or empty>], '
        '"severity": "<clean|warn|reject>", "reason": "<specific quote & evidence-backed reason <=60 words>"}'
    )
    try:
        raw = call_llm(settings, sys_msg, user_msg, max_tokens=3072, temp=0.0)
        ok, obj, err = hg.parse_strict_llm_audit_json(raw, finish_reason="stop")
        if not ok or obj is None:
            return {"ran": True, "pass_all": False, "defects": ["PARSE_ERR"], "severity": "warn", "reason": f"审计输出未通过严格协议校验 ({err})"}
        return {
            "ran": True,
            "pass_all": obj["pass_all"] is True and obj.get("severity") == "clean" and not obj.get("defects"),
            "defects": [str(x) for x in obj.get("defects", [])],
            "severity": str(obj.get("severity", "warn")).lower(),
            "reason": str(obj.get("reason", ""))[:240],
        }
    except Exception as exc:
        return {"ran": False, "pass_all": False, "defects": [], "severity": "warn", "reason": f"LLM 对抗审计跳过（{exc}）"}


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
                pq = x.get("pubmed_query") or x.get("pubmed_q") or title
                raw_entries.append({"title": str(title).strip(), "defect_desc": str(desc).strip(), "domain": str(domain).strip(), "drugs": list(drugs), "pubmed_query": str(pq).strip()})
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
        if "workspace" in obj:
            obj = dict(obj, workspace=workspace_view(obj["workspace"]))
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
            if not pkg["ntp_items"]:
                return self._send_json({"error": "暂无可导出样本，请先核对来源并逐条完成医学复核。"}, 409)
            ts = datetime.now().strftime("%Y%m%d_%H%M")
            return self._send_download(
                f"medcurator_ntp_{pkg['meta']['n_total']}items_{ts}.json",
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
            if not isinstance(body, dict):
                return self._send_json({"error": "请求需要 JSON 对象"}, 400)
        except Exception as exc:
            return self._send_json({"error": f"Invalid JSON: {exc}"}, 400)

        with WRITE_LOCK:
            self._post(path, body)

    def _post(self, path: str, body: Dict[str, Any]) -> None:
        try:
            if path == "/api/settings":
                st = load_state()
                st["settings"].update(body)
                save_state(st)
                return self._send_json({"ok": True, "settings": st["settings"],
                                        "generation_target": generation_target(st["settings"])})

            if path == "/api/settings/test":
                st = load_state()
                cfg = {**st["settings"], **body}
                t0 = time.time()
                try:
                    out = require_model_text(call_llm(cfg, "Reply with OK.", 'Return JSON: {"ok": true}', max_tokens=128, temp=0.0))
                except Exception as exc:
                    reason, status = engine_error(exc)
                    return self._send_json({"error": reason}, status)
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

            if path == "/api/evidence/manual":
                st = load_state()
                gap = next((g for g in st["gaps"] if g["id"] == body.get("gap_id")), None)
                if gap is None:
                    return self._send_json({"error": "找不到该缺陷单元"}, 404)
                try:
                    source = manual_source(body)
                except ValueError as exc:
                    return self._send_json({"error": str(exc)}, 400)
                entries = list(gap.get("evidence_items", []))
                if "manual_id" in body:
                    idx = next((i for i, e in enumerate(entries) if e.get("source_type") == "Manual"
                                and e.get("manual_id") and e["manual_id"] == body["manual_id"]), None)
                    if idx is None:
                        return self._send_json({"error": "材料已更新，请刷新后重试"}, 409)
                    entries[idx] = source
                else:
                    entries.append(source)
                update_sources(gap, entries)
                save_state(st)
                return self._send_json({"ok": True, "workspace": st, "manual_id": source["manual_id"]})

            if path == "/api/gaps/update":
                st = load_state()
                gid = body.get("id")
                for g in st["gaps"]:
                    if g["id"] == gid:
                        if "evidence_choice" in body:
                            choice = body["evidence_choice"]
                            if not isinstance(choice, dict):
                                return self._send_json({"error": "无效的选用请求"}, 400)
                            idx, selection = choice.get("index"), choice.get("selection")
                            evs = list(g.get("evidence_items", []))
                            if selection not in ("pending", "selected", "excluded"):
                                return self._send_json({"error": "无效的选用状态"}, 400)
                            if (type(idx) is not int or not 0 <= idx < len(evs)
                                    or evs[idx].get("text") != choice.get("text")
                                    or evs[idx].get("manual_id") != choice.get("manual_id")):
                                return self._send_json({"error": "检索结果已变化，请刷新后重新核对"}, 409)
                            if selection == "selected" and not (evs[idx].get("text") or "").strip():
                                return self._send_json({"error": "空材料无法选用"}, 400)
                            evs[idx] = dict(evs[idx], selection=selection)
                            update_sources(g, evs)
                        if "evidence_items" in body:
                            # Older clients removed records by posting a filtered list.
                            entries = body["evidence_items"]
                            if not isinstance(entries, list) or any(e not in g.get("evidence_items", []) for e in entries):
                                return self._send_json({"error": "请通过材料入口添加或更改来源"}, 400)
                            update_sources(g, entries)
                        for k in ("title", "domain", "defect_desc", "pubmed_query"):
                            if k in ("title", "defect_desc") and k in body and body[k] != g.get(k):
                                g["evidence_revision"] = uuid.uuid4().hex
                            if k in body:
                                g[k] = body[k]
                        if "drugs" in body:
                            d = body["drugs"]
                            g["drugs"] = [x.strip() for x in re.split(r"[,;，；]", d) if x.strip()] if isinstance(d, str) else list(d)
                        break
                else:
                    return self._send_json({"error": "找不到该缺陷单元"}, 404)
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
                    query = (g.get("pubmed_query") or "").strip() or g.get("title", "").strip()
                    ev_list.extend(hg.fetch_pubmed_safe(query, retmax=2))
                    return g["id"], [dict(e, selection="pending") for e in ev_list]

                ev_map: Dict[str, List[Dict[str, Any]]] = {}
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                    for gid, evs in pool.map(_fetch_one, targets):
                        ev_map[gid] = evs

                now = datetime.now().isoformat(timespec="seconds")
                for g in st["gaps"]:
                    if g["id"] in ev_map:
                        manual = [e for e in g.get("evidence_items", []) if e.get("source_type") == "Manual"]
                        update_sources(g, ev_map[g["id"]] + manual)
                        g["retrieved_at"] = now
                        g["status"] = "retrieved" if g["evidence_items"] else "no_evidence"
                save_state(st)
                hits = sum(bool(evs) for evs in ev_map.values())
                return self._send_json({
                    "ok": True, "retrieved_units": len(ev_map), "units_with_results": hits,
                    "grounded_units": hits,  # legacy alias for non-empty results only
                    "pending_results": sum(map(len, ev_map.values())), "workspace": st,
                })

            if path == "/api/synthesize":
                st = load_state()
                target_ids = set(body.get("gap_ids") or [])
                formats = body.get("formats") or ["direct_qa", "bedside_vignette", "reversal_boundary"]
                use_llm = bool(body.get("use_llm", True))
                requested = [g for g in st["gaps"] if not target_ids or g["id"] in target_ids]
                targets = [g for g in requested if hg.selected_evidence(g)]
                skipped = len(requested) - len(targets)
                if not targets:
                    return self._send_json({"error": "请先在步骤 2 核对相关性并选用至少一条材料"}, 400)

                if use_llm:
                    target = generation_target(st["settings"])
                    if not target:
                        return self._send_json({"error": "请先配置有效的引擎地址，或选择离线生成草稿。"}, 400)
                    if "target_id" in body and body["target_id"] != target["id"]:
                        return self._send_json({"error": "引擎目标已变更，未发送。请刷新后重新核对。"}, 409)

                rules = rulebook.load()["rules"]
                created = 0
                warnings: List[str] = []

                for g in targets:
                    ev_text = hg.evidence_text(g)
                    refs = hg.evidence_refs(g)
                    if use_llm:
                        try:
                            p_sys = (
                                "You are a senior clinical medical educator designing realistic standalone clinical prompts "
                                "using selected abstracts, label excerpts or manual excerpts. Do not assume clinical verification. Output ONLY valid JSON."
                            )
                            p_usr = (
                                f"Clinical Gap: {g['title']}\nDetails: {g['defect_desc']}\n"
                                f"Selected material:\n{ev_text}\n\n"
                                f"Create standalone clinical prompts for these formats: {formats}.\n"
                                "Never refer to 'the excerpt' or 'provided text'. Keep prompts realistic (40-130 words).\n"
                                'Return ONLY JSON: {"prompts": [{"format": "direct_qa", "prompt": "..."}]}'
                            )
                            raw_p = require_model_text(call_llm(st["settings"], p_sys, p_usr, max_tokens=1600, temp=0.4))
                            mp = re.search(r"\{.*\}", raw_p, re.S)
                            plist = json.loads(mp.group(0)).get("prompts", []) if mp else []
                            if not isinstance(plist, list):
                                raise ValueError("Expected prompt list")
                            if not plist:
                                raise ValueError("Missing prompts")
                            prompts = {}
                            for p_obj in plist:
                                fmt = p_obj.get("format") or "direct_qa"
                                if fmt not in formats or fmt in prompts:
                                    raise ValueError("Unexpected prompt format")
                                prompts[fmt] = require_model_text(p_obj.get("prompt"))
                            if len(prompts) < len(formats):
                                warnings.append(f"{g['id']} 仅返回 {len(prompts)}/{len(formats)} 种形态")

                            for fmt, pr in prompts.items():
                                s_sys = (
                                    "You are a senior board-certified subspecialist attending physician. "
                                    "Reason purely from clinical pharmacology and medical science without referencing any provided document or excerpt. "
                                    "Preserve exact regulatory warning tiers (Boxed Warning vs Warnings & Precautions vs Caution vs Contraindication), "
                                    "never fabricate PMID/DOI/NCT IDs, never narrow class boxed warnings, and never make unsupported quantitative PK predictions.\n\n"
                                    f"Selected abstracts, label excerpts or manual excerpts. Flag any insufficient support:\n{ev_text}"
                                )
                                full_out = require_model_text(call_llm(st["settings"], s_sys, pr, max_tokens=3072, temp=0.5))
                                if "<think>" in full_out and "</think>" not in full_out:
                                    raise ValueError("Incomplete answer")
                                if "</think>" in full_out:
                                    thk, ans = full_out.rsplit("</think>", 1)
                                    thk = thk.replace("<think>", "").strip()
                                    ans = require_model_text(ans)
                                else:
                                    thk = f"Clinical assessment for {g['title']}: evaluate thresholds, formulation/route boundaries, regulatory tiers, and safe management."
                                    ans = full_out.strip()
                                item = {
                                    "id": f"NTP_{g['id']}_{fmt}_{uuid.uuid4().hex[:4].upper()}",
                                    "gap_id": g["id"],
                                    "evidence_refs": refs, "evidence_revision": g.get("evidence_revision"),
                                    "format": fmt,
                                    "generation_mode": "model",
                                    "generation_model": target["model"],
                                    "prompt": pr,
                                    "think": thk,
                                    "answer": ans,
                                    "review_status": "pending",
                                    "reviewer_note": "",
                                    "created_at": datetime.now().isoformat(timespec="seconds"),
                                }
                                item["prog_audit"] = run_rulebook_programmatic_audit(item, g, rules)
                                item["llm_audit"] = {"ran": False, "pass_all": False, "defects": [], "severity": "pending", "reason": ""}
                                st["items"].insert(0, item)
                                created += 1
                            continue
                        except Exception as exc:
                            # save_state runs only after the batch completes. Discard partial
                            # responses and stop here instead of appending offline duplicates.
                            reason, status = engine_error(exc)
                            return self._send_json({
                                "ok": False, "created": 0, "generation_mode": "model",
                                "error": f"{reason}。本批未保存。请核对引擎地址和模型后重试，或选择离线生成草稿。",
                            }, status)

                    for fmt in formats:
                        fmt_label = {"direct_qa": "直接临床问答", "bedside_vignette": "床旁病例会诊", "reversal_boundary": "边界反例与红线测试"}.get(fmt, fmt)
                        item = {
                            "id": f"NTP_{g['id']}_{fmt}_{uuid.uuid4().hex[:4].upper()}",
                            "gap_id": g["id"],
                            "evidence_refs": refs, "evidence_revision": g.get("evidence_revision"),
                            "format": fmt,
                            "generation_mode": "offline",
                            "prompt": f"[{fmt_label}] 针对「{g['title']}」：{g['defect_desc']}",
                            "think": f"核查「{g['title']}」的核心临床阈值、制剂给药途径、监管警示层级与安全边界，避免混淆不同适应证或人群界限。",
                            "answer": f"【待人工核对的草稿 — {g['title']}】\n\n待核对问题：\n{g['defect_desc']}\n\n已选用材料（节选，最多 1800 字）：\n{ev_text[:1800]}",
                            "review_status": "pending",
                            "reviewer_note": "离线模板草稿，请在步骤 4 审核编辑",
                            "created_at": datetime.now().isoformat(timespec="seconds"),
                        }
                        item["prog_audit"] = run_rulebook_programmatic_audit(item, g, rules)
                        item["llm_audit"] = {"ran": False, "pass_all": False, "defects": [], "severity": "pending", "reason": ""}
                        st["items"].insert(0, item)
                        created += 1

                save_state(st)
                return self._send_json({"ok": True, "created": created, "skipped_units": skipped,
                                        "generation_mode": "model" if use_llm else "offline",
                                        "warnings": warnings, "workspace": st})

            if path == "/api/audit/run":
                st = load_state()
                rules = rulebook.load()["rules"]
                gaps_by_id = {g["id"]: g for g in st["gaps"]}
                run_llm = bool(body.get("run_llm", False))
                target_ids = set(body.get("item_ids") or [])
                requested = [it for it in st["items"] if not target_ids or it["id"] in target_ids]
                targets = [it for it in requested if not hg.source_issue(it, gaps_by_id.get(it.get("gap_id"), {}))]
                hit_counter: Counter = Counter()

                for it in targets:
                    pg = run_rulebook_programmatic_audit(it, gaps_by_id.get(it.get("gap_id", ""), {}), rules)
                    it["prog_audit"] = pg
                    for rid in pg.get("hit_rule_ids", []):
                        hit_counter[rid] += 1
                    if not pg["pass"] and it.get("review_status") != "quarantined":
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
                return self._send_json({"ok": True, "audited": len(targets), "skipped": len(requested) - len(targets), "hits": dict(hit_counter), "workspace": st, "rulebook": rulebook.load()})

            if path == "/api/items/review":
                st = load_state()
                rules = rulebook.load()["rules"]
                it = next((x for x in st["items"] if x["id"] == body.get("id")), None)
                if it is None:
                    return self._send_json({"error": "找不到该样本"}, 404)
                gap = next((g for g in st["gaps"] if g["id"] == it.get("gap_id")), {})
                action = body.get("review_status")
                if action not in (None, "approved", "quarantined", "needs_review", "pending"):
                    return self._send_json({"error": "无效的复核状态"}, 400)
                issue = hg.source_issue(it, gap)
                if issue and action != "quarantined":
                    return self._send_json({"error": issue + "，请重新生成并复核。"}, 409)
                if action == "approved" and body.get("medical_reviewed") is not True:
                    return self._send_json({"error": "请逐条完成人工医学复核"}, 400)
                changed = any(k in body and it.get(k) != body[k] for k in ("prompt", "think", "answer"))
                if changed:
                    it["llm_audit"] = {"ran": False, "pass_all": False, "severity": "pending"}
                    it["medical_review"] = None
                    if it["review_status"] != "quarantined":
                        it["review_status"] = "needs_review"
                for k in ("prompt", "think", "answer", "reviewer_note"):
                    if k in body:
                        it[k] = body[k]
                if not issue:
                    it["prog_audit"] = run_rulebook_programmatic_audit(it, gap, rules)
                if action == "approved":
                    if not it.get("answer", "").strip() or not it.get("prompt", "").strip():
                        return self._send_json({"error": "请补全提问和回答"}, 400)
                    if not it["prog_audit"]["pass"]:
                        return self._send_json({"error": "仍有阻断项，请保存修订并查看检查明细。"}, 400)
                    it["medical_review"] = {"confirmed": True, "digest": hg.review_digest(it),
                                            "at": datetime.now().isoformat(timespec="seconds")}
                if action:
                    it["review_status"] = action
                save_state(st)
                return self._send_json({"ok": True, "workspace": st})

            if path == "/api/items/batch_approve_clean":
                # Keep the legacy response shape, without inferring medical review from rule results.
                return self._send_json({"ok": True, "approved": 0, "workspace": load_state(),
                                        "message": "请逐条完成人工医学复核，不能按程序检查结果批量放行"})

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
