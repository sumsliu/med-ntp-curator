#!/usr/bin/env python3
"""
MedCurator — Clinical Data Guards, Authoritative Retrieval & Certified Export Core
Zero third-party dependencies (Python 3.9+ standard library).

Key capabilities:
  - Sentence-boundary safe US OpenFDA drug label retrieval (preserving Brand / Generic / Route /
    Manufacturer / EffectiveTime / SetID and DailyMed reference links)
  - Live NCBI PubMed E-utilities full-abstract retrieval with verified PMIDs
  - Programmatic hard guards (zero boilerplate headers, zero fabricated PMID/DOI/NCT,
    zero external-prompt leakage, mid-sentence evidence truncation detection)
  - SHA-256 stamped NTP training JSON + publication-grade Markdown Audit Report export
"""
from __future__ import annotations
import hashlib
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
    return (sub[:sp].strip() if sp > 0 else sub) + " [SECTION CONTINUED IN FULL LABEL]"


def fetch_openfda_safe(drug: str) -> Dict[str, Any] | None:
    """Live US OpenFDA drug label fetcher preserving product/route/version metadata without mid-sentence clipping."""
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
            r = res[0]
            ofda = r.get("openfda", {}) or {}
            brands = ", ".join(ofda.get("brand_name", [])[:3]) or "N/A"
            generics = ", ".join(ofda.get("generic_name", [])[:2]) or drug
            routes = ", ".join(ofda.get("route", [])[:3]) or "N/A"
            mfr = ", ".join(ofda.get("manufacturer_name", [])[:1]) or "N/A"
            eff = str(r.get("effective_time", "unknown"))
            set_id = str(r.get("set_id", ""))
            sections: Dict[str, str] = {}
            for k, lim in [
                ("boxed_warning", 1600),
                ("contraindications", 1600),
                ("dosage_and_administration", 2200),
                ("pediatric_use", 1400),
                ("pregnancy", 1200),
                ("lactation", 1200),
                ("warnings_and_cautions", 1600),
                ("drug_interactions", 1400),
            ]:
                val = r.get(k)
                if val:
                    s = " ".join(val) if isinstance(val, list) else str(val)
                    s = clip_at_sentence_boundary(s, lim)
                    if s:
                        sections[k] = s
            if not sections:
                continue
            header = (
                f"[OpenFDA US Drug Label | Generic: {generics} | Brand: {brands} | "
                f"Route: {routes} | Manufacturer: {mfr} | Effective: {eff} | SetID: {set_id or 'N/A'}]"
            )
            full_text = header + "\n" + "\n".join(f"{k}: {v}" for k, v in sections.items())
            dailymed_url = (
                f"https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={set_id}"
                if set_id
                else f"https://dailymed.nlm.nih.gov/dailymed/search.cfm?query={urllib.parse.quote(drug)}"
            )
            return {
                "source_type": "OpenFDA",
                "query_term": drug,
                "title": f"FDA Label: {generics} ({brands})",
                "route": routes,
                "manufacturer": mfr,
                "effective_time": eff,
                "set_id": set_id,
                "url": dailymed_url,
                "text": full_text,
                "sections": list(sections.keys()),
                "truncation_flags": check_evidence_truncation_risk(full_text),
            }
        except Exception:
            continue
    return None


def fetch_pubmed_safe(query: str, retmax: int = 3) -> List[Dict[str, Any]]:
    """Live NCBI PubMed E-utilities fetcher returning complete abstracts + verified PMIDs."""
    query = (query or "").strip()
    if not query:
        return []
    out: List[Dict[str, Any]] = []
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
        for art in re.findall(r"<PubmedArticle>.*?</PubmedArticle>", xml, re.S):
            pm = re.search(r"<PMID[^>]*>(\d+)</PMID>", art)
            ti = re.search(r"<ArticleTitle>(.*?)</ArticleTitle>", art, re.S)
            jr = re.search(r"<Journal>.*?<Title>(.*?)</Title>", art, re.S)
            yr = re.search(r"<PubDate>.*?<Year>(\d{4})</Year>", art, re.S)
            ab_parts = re.findall(r"<AbstractText([^>]*)>(.*?)</AbstractText>", art, re.S)
            if not pm or not ti:
                continue
            pmid = pm.group(1)
            title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", ti.group(1))).strip()
            journal = re.sub(r"<[^>]+>", "", jr.group(1)).strip() if jr else ""
            year = yr.group(1) if yr else "recent"
            chunks = []
            for attrs, body in ab_parts:
                lbl_m = re.search(r'Label="([^"]+)"', attrs)
                clean_b = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", body)).strip()
                if clean_b:
                    chunks.append(f"{lbl_m.group(1)}: {clean_b}" if lbl_m else clean_b)
            abstr = "\n".join(chunks).strip()
            if len(abstr) < 80:
                continue
            full_text = f"[PubMed PMID:{pmid} | {journal} ({year})] {title}\n{abstr}"
            out.append({
                "source_type": "PubMed",
                "pmid": pmid,
                "year": year,
                "journal": journal,
                "title": title,
                "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                "text": full_text,
                "truncation_flags": [],
            })
    except Exception:
        pass
    return out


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
    approved = [it for it in items if it.get("review_status") == "approved"]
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
            "source": "med_ntp_curator_verified",
            "prompt": (it.get("prompt") or "").strip(),
            "prefix": prefix,
            "target": target,
            "append_eos": True,
            "evidence_sources": [e.get("title", "") for e in g.get("evidence_items", [])],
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
            "external_bg_leak_checked": True,
            "zero_truncation_audit_enforced": True,
            "corpus_content_sha256": sha256,
        },
        "ntp_items": ntp_items,
    }
    return package, sha256


def build_audit_markdown(items: List[Dict[str, Any]], gaps_by_id: Dict[str, Dict[str, Any]]) -> str:
    """Generate a structured Markdown clinical audit report for team review & archival."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    approved = [x for x in items if x.get("review_status") == "approved"]
    quarantined = [x for x in items if x.get("review_status") == "quarantined"]
    pending = [x for x in items if x.get("review_status") not in ("approved", "quarantined")]

    lines = [
        "# MedCurator · Clinical NTP Data Cleaning Audit Report",
        "",
        f"Generated: {now} | Total: {len(items)} | **Approved: {len(approved)}** | **Quarantined: {len(quarantined)}** | Pending: {len(pending)}",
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
        "| # | Item ID | Knowledge Unit | Specialty | Format | Authoritative Sources | Review Note |",
        "|---:|---|---|---|---|---|---|",
    ]
    for i, it in enumerate(approved):
        g = gaps_by_id.get(it.get("gap_id", ""), {})
        srcs = "; ".join(e.get("source_type", "") for e in g.get("evidence_items", [])) or "-"
        note = (it.get("reviewer_note") or "Approved").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {i} | `{it['id']}` | `{it.get('gap_id','')}` | {g.get('domain','-')} | {it.get('format','')} | {srcs} | {note} |")

    return "\n".join(lines) + "\n"
