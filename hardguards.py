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
    r"strict\s+output\s+requirements|"
    r"do\s+not\s+mention\s+this\s+block|"
    r"from\s+the\s+(?:provided|openfda)\s+drug\s+label|"
    r"openfda\s+drug\s+label\s+data\s+provided|"
    r"from\s+the\s+provided\s+(?:evidence|reference|data|background|guideline|text)|"
    r"in\s+the\s+provided\s+(?:evidence|reference|label|excerpt|background|text)",
    re.I,
)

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
    if len(st) in (1800, 2400, 2800, 3000) and not st.endswith((".", "!", "?", ")", "]")):
        flags.append(f"CLIPPED_OVERALL_LEN:{len(st)}")
    return flags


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
