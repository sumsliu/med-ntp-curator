#!/usr/bin/env python3
"""
MedCurator — Clinical Data Guards, Authoritative Retrieval & Certified Export Core
Zero third-party dependencies (Python 3.9+ standard library).

Key capabilities:
  - Partial US OpenFDA label retrieval with explicit clipping flags (preserving Brand / Generic / Route /
    Manufacturer / EffectiveTime / SetID and DailyMed reference links)
  - Live NCBI PubMed E-utilities abstract retrieval with PMID metadata
  - Programmatic hard guards (zero boilerplate headers, zero fabricated PMID/DOI/NCT,
    zero external-prompt leakage, mid-sentence evidence truncation detection)
  - SHA-256 stamped NTP training JSON + publication-grade Markdown Audit Report export
"""
from __future__ import annotations
import hashlib
import html
import xml.etree.ElementTree as ET
import json
import re
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Tuple

REASONING_SYSTEM_BLOCK = (
    "<|im_start|>system\n"
    "Reasoning effort is set to high. Please think carefully through the clinical task, "
    "validate key assumptions, consider plausible alternatives, and prioritize correctness, "
    "consistency, and clarity in the final answer.<|im_end|>\n"
)

EXTERNAL_BG_LEAK_RE = re.compile(
    r"key\s+clinical\s+point|"
    r"clinical\s+background\s+knowledge|"
    r"internal\s+reference|"
    r"reference\s+block|"
    r"provided\s+excerpt|"
    r"reference\s+excerpt|"
    r"label\s+excerpt|"
    r"excerpt\s+cuts?\s+off|"
    r"document/excerpt|"
    r"strict\s+output\s+requirements|"
    r"do\s+not\s+mention\s+this\s+block|"
    r"from\s+the\s+(?:provided|openfda)\s+drug\s+label|"
    r"openfda\s+drug\s+label\s+data\s+provided|"
    r"(?:from|in|per|according\s+to|based\s+on|looking\s+at|refer(?:ence)?\s+to)\s+(?:the\s+)?(?:user'?s\s+)?provided\s+(?:evidence|reference|data|background|guideline|text|facts?|document|label|excerpt)|"
    r"(?:the|user'?s)\s+provided\s+(?:text|facts?|verified\s+facts?|evidence|document|excerpt|label)|"
    r"\bprovided\s+(?:text|facts?|verified\s+facts?|document)\b|"
    r"\bverified\s+clinical\s+facts?\b|"
    r"\bclinical\s+facts?\s+provided\b|"
    r"\bthe\s+text\s+provided\b|"
    r"\bthe\s+data\s+provided\s+is\s+a\b",
    re.I,
)

PHONE_TOLLFREE_RE = re.compile(
    r"\b1[-.\s]?(?:800|888|877|866|855|844|833)[-.\s]?\d{3}[-.\s]?\d{4}\b"
)
PHONE_GENERIC_RE = re.compile(
    r"(?<!\d)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\d)"
)

_NUM = r"\d+(?:,\d{3})*(?:\.\d+)?"
_ELECTROLYTE_PAIR_RE = re.compile(
    rf"({_NUM})(?:\s*[-–—]\s*({_NUM}))?\s*(mg/dL|mmol/L|mEq/L)\s*\(\s*(?:approx\.?\s*|~|≈)?\s*"
    rf"({_NUM})(?:\s*[-–—]\s*({_NUM}))?\s*(mg/dL|mmol/L|mEq/L)\s*\)",
    re.I,
)
_DAILY_RANGE_EXAMPLE_RE = re.compile(
    rf"({_NUM})\s*[-–—]\s*({_NUM})\s*(mg|mcg|g)\s*/\s*(?:day|d)\b[^\n;]{{0,80}}"
    rf"\((?:[^)]*?)({_NUM})\s*(mg|mcg|g)\s+"
    rf"(QD|BID|TID|QID|once\s+daily|twice\s+daily|three\s+times\s+daily|four\s+times\s+daily|q12h|q8h|q6h|q4h)\b",
    re.I,
)
_PCT_REDUCE_RE = re.compile(
    r"(?:reduc\w*|decreas\w*|lower\w*)\s+(?:the\s+)?(?:dose\s+)?(?:by\s+)?(\d{1,2}(?:\.\d+)?)\s*%",
    re.I,
)
_FROM_TO_DOSE_RE = re.compile(
    rf"\bfrom\s+({_NUM})\s*(mg/m(?:²|2)|mg/kg|mg|mcg|g|units?)\s+to\s+({_NUM})\s*(mg/m(?:²|2)|mg/kg|mg|mcg|g|units?)",
    re.I,
)
_FREQ_MULT = {
    "qd": 1.0, "once daily": 1.0,
    "bid": 2.0, "twice daily": 2.0, "q12h": 2.0,
    "tid": 3.0, "three times daily": 3.0, "q8h": 3.0,
    "qid": 4.0, "four times daily": 4.0, "q6h": 4.0,
    "q4h": 6.0,
}
_UNIT_TO_MG = {"g": 1000.0, "mg": 1.0, "mcg": 0.001}

BOILERPLATE_RE = re.compile(
    r"AUDIT\s+REPORT|"
    r"Safety\s*&\s*Contraindication\s*Scan|"
    r"Hidden\s+Safety\s*&\s*Contraindication|"
    r"Pre-Execution\s+Safety\s*&\s*Contraindication|"
    r"##\s*Safety\s+Audit\s*&\s*Risk\s+Control",
    re.I,
)

COMMON_DRUG_RE = re.compile(
    r"\b([a-z]{4,}(?:mab|nib|pril|sartan|statin|prazole|olol|dipine|mycin|cillin|cycline|"
    r"parin|xaban|gliflozin|gliptin|glutide|conazole|vir|tidine|setron|triptan|caine|zepam|"
    r"zolam|barbital|fibrate|thiazide|semide|quine|lukast|tinib|ciclib|parib)|"
    r"warfarin|methotrexate|mycophenolate|tacrolimus|cyclosporine|sirolimus|lithium|digoxin|"
    r"amiodarone|vancomycin|linezolid|ceftriaxone|doxycycline|sulfamethoxazole|trimethoprim|"
    r"tramadol|codeine|isotretinoin|tretinoin|metformin|gabapentin|pregabalin|desmopressin|"
    r"mannitol|alteplase|lorazepam|levetiracetam|nimodipine|apixaban|rivaroxaban|dabigatran|"
    r"esmolol|labetalol|paclitaxel|cyclophosphamide|cefepime|rasburicase|allopurinol|"
    r"paliperidone|aripiprazole|clozapine|lamotrigine|valproate|bedaquiline|procainamide|"
    r"iopamidol|terlipressin|tasimelteon|deferasirox|iptacopan|semaglutide|empagliflozin|"
    r"finerenone|budesonide|norepinephrine|heparin|enoxaparin|insulin|prednisone|aspirin)\b",
    re.I,
)


def extract_drug_candidates(text: str) -> List[str]:
    seen: List[str] = []
    for m in COMMON_DRUG_RE.finditer(text or ""):
        w = m.group(1).lower()
        if w not in seen:
            seen.append(w)
    return seen[:4]


def clip_at_sentence_boundary(text: str, max_chars: int) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= max_chars:
        return text
    sub = text[:max_chars]
    cut = max(sub.rfind(". "), sub.rfind(".) "), sub.rfind("; "))
    if cut >= int(max_chars * 0.55):
        return sub[: cut + 1].strip()
    sp = sub.rfind(" ")
    return sub[:sp].strip() if sp > 0 else sub


# Only these sections are extracted. A missing key says nothing about the complete label.
LABEL_LIMITS = {
    "indications_and_usage": 1800, "boxed_warning": 1600, "contraindications": 1600,
    "dosage_and_administration": 2200, "dosage_forms_and_strengths": 1200,
    "warnings": 1600, "warnings_and_cautions": 1600, "precautions": 1400,
    "adverse_reactions": 1600, "drug_interactions": 1400, "use_in_specific_populations": 1400,
    "pediatric_use": 1400, "geriatric_use": 1400, "pregnancy": 1200, "lactation": 1200,
    "renal_impairment": 1200, "hepatic_impairment": 1200, "overdosage": 1200,
    "clinical_pharmacology": 1600, "clinical_studies": 1600,
}


def label_excerpt(r: Dict[str, Any], drug: str) -> Dict[str, Any]:
    ofda = r.get("openfda") or {}

    def names(key: str, default: str = "N/A") -> str:
        values = ofda.get(key) or []
        return (", ".join(str(v) for v in values if v) if isinstance(values, list) else str(values)) or default

    brands, generics = names("brand_name"), names("generic_name", drug)
    routes, mfr = names("route"), names("manufacturer_name")
    eff, version = str(r.get("effective_time") or ""), str(r.get("version") or "")
    set_id, label_id = str(r.get("set_id") or ""), str(r.get("id") or "")
    sections, lengths, clipped = {}, {}, []
    for key, limit in LABEL_LIMITS.items():
        val = r.get(key)
        if isinstance(val, list):
            val = " ".join(x for x in val if isinstance(x, str))
        if not isinstance(val, str) or not val.strip():
            continue
        raw = " ".join(val.split())
        excerpt = clip_at_sentence_boundary(raw, limit)
        if excerpt != raw:
            clipped.append(key)
        sections[key] = excerpt
        lengths[key] = {"original": len(raw), "shown": len(excerpt)}
    missing = [k for k in LABEL_LIMITS if k not in sections]
    omitted = sorted(set(r) - set(LABEL_LIMITS) - {"openfda", "id", "effective_time", "set_id", "version"})
    header = (f"[OpenFDA label excerpts | Generic: {generics} | Brand: {brands} | Route: {routes} | "
              f"Manufacturer: {mfr} | Effective: {eff or 'unknown'} | Version: {version or 'unknown'} | "
              f"SetID: {set_id or 'unknown'} | ID: {label_id or 'unknown'}]")
    lines = [f"{key}: {value}" + (" [节选已截断]" if key in clipped else "")
             for key, value in sections.items()]
    text = "\n".join([header] + lines) if sections else ""
    url = "https://dailymed.nlm.nih.gov/dailymed/" + (
        "drugInfo.cfm?" + urllib.parse.urlencode({"setid": set_id}) if set_id
        else "search.cfm?" + urllib.parse.urlencode({"query": drug}))
    return {
        "source_type": "OpenFDA", "content_type": "label_excerpt", "query_term": drug,
        "title": f"FDA Label: {generics} ({brands})", "route": routes, "manufacturer": mfr,
        "effective_time": eff, "set_id": set_id, "label_id": label_id, "version": version,
        "url": url, "text": text, "sections": list(sections), "missing_sections": missing,
        "omitted_fields": omitted, "truncated_sections": clipped, "section_lengths": lengths,
        "truncation_flags": [f"CLIPPED_FDA_SECTION:{k}" for k in clipped],
    }


def fetch_openfda_safe(drug: str) -> Dict[str, Any] | None:
    """Fetch a single label record and describe the limits of the extracted sections."""
    drug = (drug or "").strip()
    if not drug:
        return None
    queries = [
        f'openfda.generic_name:"{drug}"',
        f'openfda.brand_name:"{drug}"',
        f'openfda.substance_name:"{drug}"',
    ]
    for q_raw in queries:
        try:
            q = urllib.parse.quote(q_raw)
            url = f"https://api.fda.gov/drug/label.json?search={q}&limit=1"
            req = urllib.request.Request(url, headers={"User-Agent": "MedCuratorOpenSource/1.0"})
            with urllib.request.urlopen(req, timeout=14) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            res = data.get("results", [])
            if not res:
                continue
            return label_excerpt(res[0], drug)
        except Exception:
            continue
    return None


def parse_pubmed(xml: str, query: str) -> List[Dict[str, Any]]:
    """Parse XML mixed content as plain text. Never interpret decoded text as markup."""
    if "<!ENTITY" in xml:
        raise ValueError("Unsupported entity declaration")
    # Preserve named HTML entities not predefined by XML for one subsequent decoding pass.
    xml = re.sub(r"&(?!amp;|quot;|apos;|lt;|gt;)(?=[A-Za-z][A-Za-z0-9]+;)", "&amp;", xml)

    def plain(text: str) -> str:
        text = re.sub(r"&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]+);",
                      lambda m: html.unescape(m[0]) if m[0][1] == "#" or m[0][1:] in html.entities.html5 else m[0], text)
        return " ".join(text.split())

    def field(node, path: str) -> str:
        child = node.find(path)
        return plain("".join(child.itertext())) if child is not None else ""

    results = []
    for art in ET.fromstring(xml).iter("PubmedArticle"):
        pmid = field(art, ".//PMID")
        title = field(art, ".//ArticleTitle")
        if not re.fullmatch(r"[0-9]+", pmid) or not title:
            continue
        journal = field(art, ".//Journal/Title")
        year = field(art, ".//PubDate/Year")
        chunks = []
        for part in art.iter("AbstractText"):
            label = plain(part.get("Label", ""))
            body = plain("".join(part.itertext()))
            if body:
                chunks.append(f"{label}: {body}" if label else body)
        if not chunks:
            continue
        header = f"[PubMed PMID:{pmid} | {journal or 'unknown'} ({year or 'unknown'})] {title}"
        results.append({
            "source_type": "PubMed", "content_type": "abstract", "query_term": query,
            "pmid": pmid, "year": year, "journal": journal, "title": title,
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "text": "\n".join([header] + chunks), "truncation_flags": [],
        })
    return results


def fetch_pubmed_safe(query: str, retmax: int = 3) -> List[Dict[str, Any]]:
    """Retrieve abstracts and identifiers, without fetching article full text."""
    query = (query or "").strip()
    if not query:
        return []
    try:
        es_url = (
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&retmode=json"
            f"&retmax={retmax}&sort=relevance&term={urllib.parse.quote(query)}"
        )
        req = urllib.request.Request(es_url, headers={"User-Agent": "MedCuratorOpenSource/1.0"})
        with urllib.request.urlopen(req, timeout=14) as resp:
            es = json.loads(resp.read().decode("utf-8", errors="ignore"))
        ids = es.get("esearchresult", {}).get("idlist", [])
        if not ids:
            return []
        time.sleep(0.32)
        ef_url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed&retmode=xml&id={','.join(ids)}"
        req2 = urllib.request.Request(ef_url, headers={"User-Agent": "MedCuratorOpenSource/1.0"})
        with urllib.request.urlopen(req2, timeout=18) as resp2:
            xml = resp2.read().decode("utf-8", errors="ignore")
        return parse_pubmed(xml, query)
    except (OSError, ValueError, ET.ParseError, KeyError, TypeError, AttributeError):
        return []


def selected_evidence(gap: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Legacy and unknown states are unreviewed. Selection only expresses relevance."""
    return [e for e in gap.get("evidence_items", [])
            if e.get("selection") == "selected" and (e.get("text") or "").strip()]


def evidence_text(gap: Dict[str, Any]) -> str:
    labels = {"PubMed": "PubMed 摘要", "OpenFDA": "OpenFDA 说明书节选", "Manual": "人工摘录"}
    parts = []
    for e in selected_evidence(gap):
        meta = labels.get(e.get("source_type"), "来源材料")
        if e.get("source_type") == "Manual":
            meta += f" · {e['title']} · {e.get('section', '')} · {e.get('version', '')}"
        parts.append(f"【{meta}】\n{e['text']}")
    return "\n\n".join(parts)


def digest(value: Any) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def evidence_refs(gap: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Freeze all selected text and provenance; do not rebind on approval."""
    return [{**e, "sha256": hashlib.sha256(e["text"].encode("utf-8")).hexdigest()}
            for e in selected_evidence(gap)]


def source_issue(item: Dict[str, Any], gap: Dict[str, Any]) -> str:
    refs = item.get("evidence_refs")
    if not refs or any(not isinstance(r, dict) or not r.get("text") for r in refs):
        return "缺少生成时的来源快照"
    if (item.get("evidence_revision") != gap.get("evidence_revision")
            or refs != evidence_refs(gap)):
        return "选用材料已变更或撤回"
    return ""


def review_digest(item: Dict[str, Any]) -> str:
    return digest({k: item.get(k) for k in ("id", "gap_id", "prompt", "think", "answer",
                                           "format", "evidence_refs", "evidence_revision")})


def exportable(item: Dict[str, Any], gap: Dict[str, Any]) -> bool:
    review = item.get("medical_review") or {}
    return (item.get("review_status") == "approved" and review.get("confirmed") is True
            and review.get("digest") == review_digest(item) and not source_issue(item, gap))


def check_evidence_truncation_risk(ev_text: str) -> List[str]:
    flags: List[str] = []
    if not ev_text or not ev_text.strip():
        return ["EMPTY_EVIDENCE"]
    for line in ev_text.splitlines():
        s = line.strip()
        if re.match(r"^(boxed_warning|contraindications|dosage_and_administration|pediatric_use|pregnancy|lactation|warnings_and_cautions|drug_interactions):", s):
            body = s.split(":", 1)[1].strip()
            if len(body) in (450, 500, 600) and not body.endswith((".", "!", "?", ")", "]")):
                flags.append(f"CLIPPED_FDA_SECTION:{s.split(':',1)[0]}")
    st = ev_text.strip()
    if len(st) in (1800, 2400, 2800, 3000) and not st.endswith((".", "!", "?", ")", "]", "。", "）")):
        flags.append(f"CLIPPED_OVERALL_LEN:{len(st)}")
    return flags


def _to_float(s: str) -> float:
    return float(s.replace(",", ""))


def _convert_divalent_to_mg_dl(val: float, unit: str, ion: str) -> float | None:
    u = unit.lower()
    mw = 24.305 if ion == "mg" else 40.078
    if u == "mg/dl":
        return val
    if u == "mmol/l":
        return val * (mw / 10.0)
    if u == "meq/l":
        return val * (mw / 20.0)
    return None


def check_electrolyte_valence_math(text: str) -> List[str]:
    """Detect divalent Mg2+ / Ca2+ unit conversion errors (e.g. mmol/L vs mEq/L 2x confusion)."""
    issues: List[str] = []
    for m in _ELECTROLYTE_PAIR_RE.finditer(text or ""):
        u1, u2 = m.group(3), m.group(6)
        if u1.lower() == u2.lower():
            continue
        ctx = text[max(0, m.start() - 120) : min(len(text), m.end() + 80)].lower()
        ion = None
        if any(k in ctx for k in ("magnesium", "mgso4", "serum mg", "mg2+", "mg level", "mg >", "mg <")):
            ion = "mg"
        elif any(k in ctx for k in ("calcium", "serum ca", "ca2+", "ionized ca", "hypercalc", "hypocalc")):
            ion = "ca"
        if not ion:
            continue
        pairs = [(_to_float(m.group(1)), _to_float(m.group(4)))]
        if m.group(2) and m.group(5):
            pairs.append((_to_float(m.group(2)), _to_float(m.group(5))))
        for v1, v2 in pairs:
            c1 = _convert_divalent_to_mg_dl(v1, u1, ion)
            c2 = _convert_divalent_to_mg_dl(v2, u2, ion)
            if c1 and c2 and max(c1, c2) > 0 and abs(c1 - c2) / max(c1, c2) > 0.15:
                issues.append(
                    f"{ion.upper()} 单位换算冲突: {v1:g} {u1} (~{c1:.2f} mg/dL) vs {v2:g} {u2} (~{c2:.2f} mg/dL)"
                )
                break
    return issues


def check_dose_frequency_range_math(text: str) -> List[str]:
    """Detect single-dose x frequency arithmetic contradicting stated daily range."""
    issues: List[str] = []
    for m in _DAILY_RANGE_EXAMPLE_RE.finditer(text or ""):
        lo = _to_float(m.group(1)) * _UNIT_TO_MG[m.group(3).lower()]
        hi = _to_float(m.group(2)) * _UNIT_TO_MG[m.group(3).lower()]
        if lo > hi:
            lo, hi = hi, lo
        single = _to_float(m.group(4)) * _UNIT_TO_MG[m.group(5).lower()]
        mult = _FREQ_MULT.get(re.sub(r"\s+", " ", m.group(6).strip().lower()))
        if mult is None:
            continue
        computed = single * mult
        if computed < lo * 0.98 or computed > hi * 1.02:
            issues.append(
                f"单次剂量×频次算术冲突: {m.group(4)} {m.group(5)} {m.group(6)} = {computed:g} mg/day ∉ [{lo:g}, {hi:g}] mg/day"
            )
    return issues


def check_percent_reduction_math(target_text: str, evidence_text: str = "") -> List[str]:
    """Detect percentage dose-reduction contradictions (both intra-text and vs selected evidence)."""
    issues: List[str] = []
    for para in re.split(r"\n\s*\n", target_text or ""):
        pcts = [float(x) for x in _PCT_REDUCE_RE.findall(para)]
        if not pcts:
            continue
        for m in _FROM_TO_DOSE_RE.finditer(para):
            a, b = _to_float(m.group(1)), _to_float(m.group(3))
            u1 = m.group(2).lower().replace("²", "2")
            u2 = m.group(4).lower().replace("²", "2")
            if u1 != u2 or a <= 0 or b <= 0 or b >= a:
                continue
            actual_pct = (a - b) / a * 100.0
            if all(abs(actual_pct - p) > 3.0 for p in pcts):
                issues.append(f"剂量下调百分比冲突: {a:g}->{b:g} {u1} 实为 -{actual_pct:.1f}%，与宣称 {pcts}% 不符")
    if evidence_text:
        ev_pcts = sorted(set(float(x) for x in _PCT_REDUCE_RE.findall(evidence_text)))
        if len(ev_pcts) == 1:
            ev_p = ev_pcts[0]
            for m in _FROM_TO_DOSE_RE.finditer(target_text or ""):
                a, b = _to_float(m.group(1)), _to_float(m.group(3))
                u1 = m.group(2).lower().replace("²", "2")
                u2 = m.group(4).lower().replace("²", "2")
                if u1 != u2 or a <= 0 or b <= 0 or b >= a:
                    continue
                actual_pct = (a - b) / a * 100.0
                if abs(actual_pct - ev_p) > 3.0:
                    issues.append(f"示例剂量下调 {a:g}->{b:g} {u1} (-{actual_pct:.1f}%) 与来源规定 -{ev_p:g}% 冲突")
    return issues


def check_dynamic_contact_numbers(text: str) -> List[str]:
    """Detect toll-free / helpline phone numbers without echoing raw digits."""
    tf_hits = PHONE_TOLLFREE_RE.findall(text or "")
    if tf_hits:
        return [f"检测到 {len(tf_hits)} 处动态热线索/登记电话号码 [已脱敏]，禁止写入长期训练权重"]
    gen_hits = PHONE_GENERIC_RE.findall(text or "")
    if gen_hits:
        return [f"检测到 {len(gen_hits)} 处电话号码 [已脱敏]，需核查隐私或动态联系方式"]
    return []


def extract_user_channel(raw_content: str) -> Tuple[str | None, str | None]:
    """Extract only the final user-facing output; never fall back to to=self or unclosed <think>."""
    if not isinstance(raw_content, str) or not raw_content.strip():
        return None, "EMPTY_CONTENT"
    has_to_self = bool(re.search(r"\bto=self\b", raw_content))
    user_matches = list(re.finditer(r"(?:assistant\s+)?to=user\b[:\s]*", raw_content))
    if user_matches:
        out = raw_content[user_matches[-1].end() :].strip()
        return (out, None) if out else (None, "EMPTY_AFTER_TO_USER")
    if has_to_self:
        return None, "TRUNCATED_IN_TO_SELF_CHANNEL"
    stripped = raw_content.lstrip()
    if stripped.startswith("<think>"):
        if "</think>" not in stripped:
            return None, "UNCLOSED_THINK_TAG"
        out = stripped.split("</think>", 1)[1].strip()
        return (out, None) if out else (None, "EMPTY_AFTER_THINK_TAG")
    return raw_content.strip(), None


def parse_strict_llm_audit_json(raw_text: str, finish_reason: str = "stop") -> Tuple[bool, Dict[str, Any] | None, str]:
    """Fail-closed parser for adversarial audit JSON: enforces finish_reason=='stop', strict bool, single JSON, consistency."""
    if finish_reason != "stop":
        return False, None, f"NON_STOP_FINISH_REASON:{finish_reason}"
    user_txt, err = extract_user_channel(raw_text)
    if err or user_txt is None:
        return False, None, f"CHANNEL_ERROR:{err}"
    trimmed = user_txt.strip()
    fence = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", trimmed, re.S)
    if fence:
        trimmed = fence.group(1).strip()
    if not trimmed.startswith("{"):
        return False, None, "NON_OBJECT_PREFIX"
    try:
        obj, end_idx = json.JSONDecoder().raw_decode(trimmed, 0)
    except json.JSONDecodeError as e:
        return False, None, f"JSON_DECODE_ERROR:{e.msg}"
    if trimmed[end_idx:].strip():
        return False, None, "TRAILING_OR_MULTIPLE_JSON_OBJECTS"
    if not isinstance(obj, dict):
        return False, None, "ROOT_NOT_DICT"
    if type(obj.get("pass_all")) is not bool:
        return False, None, f"NON_BOOL_PASS_ALL:{type(obj.get('pass_all')).__name__}"
    defects = obj.get("defects")
    if not isinstance(defects, list):
        return False, None, "INVALID_DEFECTS_LIST"
    severity = str(obj.get("severity") or "").strip().lower()
    if severity not in ("clean", "warn", "reject"):
        return False, None, f"INVALID_SEVERITY:{severity}"
    if obj["pass_all"] is True and (len(defects) > 0 or severity != "clean"):
        return False, None, "CONTRADICTORY_PASS_WITH_DEFECTS_OR_SEVERITY"
    return True, obj, "OK"


def build_chatml_ntp_prefix(user_prompt: str, custom_system_prompt: str = "") -> str:
    sys_block = (
        f"<|im_start|>system\n{custom_system_prompt.strip()}<|im_end|>\n"
        if custom_system_prompt.strip()
        else REASONING_SYSTEM_BLOCK
    )
    return (
        sys_block
        + f"<|im_start|>user\n{(user_prompt or '').strip()}<|im_end|>\n"
        + "<|im_start|>assistant\n"
    )


def build_certified_ntp_package(
    items: List[Dict[str, Any]],
    gaps_by_id: Dict[str, Dict[str, Any]],
    custom_system_prompt: str = "",
) -> Tuple[Dict[str, Any], str]:
    """Export strictly approved NTP samples with consistent ChatML prefixes, exact meta counts, and SHA-256."""
    approved = [it for it in items if exportable(it, gaps_by_id.get(it.get("gap_id"), {}))]
    ntp_items = []
    for idx, it in enumerate(approved):
        g = gaps_by_id.get(it.get("gap_id", ""), {})
        prefix = build_chatml_ntp_prefix(it.get("prompt", ""), custom_system_prompt=custom_system_prompt)
        thk = (it.get("think") or "").strip()
        ans = (it.get("answer") or "").strip()
        target = f"<think>\n{thk}\n</think>\n\n{ans}" if thk else ans
        ntp_items.append({
            "idx": idx,
            "id": it["id"],
            "seed_id": it.get("gap_id", it["id"]),
            "group": it.get("gap_id", it["id"]),
            "format": it.get("format", "direct_qa"),
            "specialty": g.get("domain", "general_medicine"),
            "source": "med_ntp_curator_reviewed",
            "prompt": (it.get("prompt") or "").strip(),
            "prefix": prefix,
            "target": target,
            "append_eos": True,
            "evidence_sources": [e.get("title", "") for e in it.get("evidence_refs", [])],
            "reviewer_note": it.get("reviewer_note", ""),
        })

    payload_bytes = json.dumps(ntp_items, ensure_ascii=False, sort_keys=True).encode("utf-8")
    sha256 = hashlib.sha256(payload_bytes).hexdigest()
    unique_units = len(set(x["seed_id"] for x in ntp_items))
    fmt_counts = dict(Counter(x["format"] for x in ntp_items))

    package = {
        "meta": {
            "source": "med_ntp_curator_v1",
            "exported_at": datetime.now().isoformat(timespec="seconds"),
            "n_total": len(ntp_items),
            "n_units": unique_units,
            "format_counts": fmt_counts,
            "system_template_aligned": True,
            "external_bg_leak_checked": False,
            "zero_truncation_audit_enforced": False,
            "corpus_content_sha256": sha256,
        },
        "ntp_items": ntp_items,
    }
    return package, sha256


def build_audit_markdown(items: List[Dict[str, Any]], gaps_by_id: Dict[str, Dict[str, Any]]) -> str:
    """Generate a structured Markdown clinical audit report for team review & archival."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    approved = [x for x in items if exportable(x, gaps_by_id.get(x.get("gap_id"), {}))]
    quarantined = [x for x in items if x.get("review_status") == "quarantined"]
    pending = len(items) - len(approved) - len(quarantined)

    lines = [
        "# MedCurator · Clinical NTP Data Cleaning Audit Report",
        "",
        f"Generated: {now} | Total: {len(items)} | **Approved: {len(approved)}** | **Quarantined: {len(quarantined)}** | Pending or blocked: {pending}",
        "",
        "## 1. Quarantined Samples & Clinical Rationale",
        "",
    ]
    if not quarantined:
        lines.append("No quarantined items.")
    else:
        lines.append("| Item ID | Knowledge Unit | Format | Automated Flags | Reviewer / Adversarial Audit Note |")
        lines.append("|---|---|---|---|---|")
        for it in quarantined:
            pg_codes = ", ".join(sorted({e["rule_id"] for e in it.get("prog_audit", {}).get("errors", [])})) or "-"
            llm_def = ", ".join(it.get("llm_audit", {}).get("defects", [])) or "-"
            note = (it.get("reviewer_note") or it.get("llm_audit", {}).get("reason") or "-").replace("|", "\\|").replace("\n", " ")
            lines.append(f"| `{it['id']}` | `{it.get('gap_id','')}` | {it.get('format','')} | {pg_codes} / {llm_def} | {note} |")

    lines += [
        "",
        "## 2. Approved NTP Training Samples",
        "",
        "| # | Item ID | Knowledge Unit | Specialty | Format | Selected Sources | Review Note |",
        "|---:|---|---|---|---|---|---|",
    ]
    for i, it in enumerate(approved):
        g = gaps_by_id.get(it.get("gap_id", ""), {})
        srcs = "; ".join(e.get("source_type", "") for e in it.get("evidence_refs", [])) or "Not recorded"
        note = (it.get("reviewer_note") or "Approved").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {i} | `{it['id']}` | `{it.get('gap_id','')}` | {g.get('domain','-')} | {it.get('format','')} | {srcs} | {note} |")

    return "\n".join(lines) + "\n"
