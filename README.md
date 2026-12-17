# MedCurator — Clinical NTP Knowledge Curation & Adversarial Rulebook Studio

**MedCurator** is a lightweight, zero-dependency, open-source desktop & web workbench designed specifically for **clinical knowledge retrieval, multi-format data curation, zero-truncation adversarial auditing, and human-in-the-loop quarantine** prior to medical LLM Next-Token Prediction (NTP) training.

> **Scope**: This repository open-sources **only the standalone clinical data curation & cleaning software**. It is completely model-agnostic and works with any OpenAI-compatible inference API (or offline with structured drafts and deterministic programmatic guards).

---

## Why MedCurator?

Standard medical fine-tuning pipelines routinely suffer from subtle, high-severity data defects that silently degrade clinical reliability:
- **Mid-sentence FDA label truncation**: Hard-slicing a label section at 500 characters can cut off a clause (e.g., conflating ceftriaxone's 41-week postmenstrual age premature neonate contraindication with the ≤28-day IV calcium contraindication).
- **Broken table row-span alignment**: Flattening drug-label dosing tables can swap treatment durations across indications (e.g., linezolid Table 1 cSSSI 10–14 days vs. VRE 14–28 days).
- **Formulation, route, and label-version mismatches**: Pulling an intrathecal contrast label for an IV CT question, or overlooking updated pediatric dosing indications.
- **Regulatory tier misrepresentation**: Conflating a *Boxed Warning*, *Warnings & Precautions (Section 5.x)*, *Caution*, and an *Absolute Contraindication*.
- **External prompt leakage & fabricated citations**: Thinking traces (`<think>`) echoing unprovided reference snippets or inventing non-existent PMIDs/DOIs/NCTs.

MedCurator encodes these lessons into a **5-step interactive curation workflow** backed by a **versioned, continuously evolvable Cleaning Rulebook**.

---

## Core Features

1. **Gap Intake (`① 知识缺陷导入`)**: Drag-and-drop `JSON / JSONL / CSV / Markdown / TXT` model error reports or enter clinical knowledge gaps manually (auto-extracts drug names & PubMed search queries; includes 5 built-in clinical showcase examples).
2. **Live Authoritative Retrieval (`② 权威联网检索`)**:
   - **US OpenFDA Drug Labels**: Sentence-boundary safe fetching that preserves `Generic / Brand / Route / Manufacturer / EffectiveTime / SetID` and direct DailyMed links — zero mid-sentence clipping.
   - **NCBI PubMed E-utilities**: Full un-truncated abstracts with verified PMIDs and direct PubMed links.
3. **Multi-Format Clinical Expansion (`③ 三形态循证生成`)**: Expands each verified knowledge unit across 3 clinical perspectives (`direct_qa`, `bedside_vignette`, `reversal_boundary`) using any OpenAI-compatible API — or generates clean offline structured drafts for manual clinical authoring.
4. **Rulebook-Driven Full-Text Audit & 3-Pane Human Review (`④ 审计与复核台`)**:
   - Zero-cost programmatic hard rules + zero-truncation full-text LLM adversarial audit compiled dynamically from the active Rulebook.
   - Synchronized **3-Pane Clinical Inspector** (*Un-truncated Authoritative Evidence* | *`<think>` Trace* | *Final Clinical Answer*) with inline editing, one-click **Approve / Quarantine**, clinical reviewer notes, and **one-click promotion of any reviewer note into a new permanent Rulebook rule**.
5. **Living Versioned Cleaning Rulebook (`★ 清洗规则库`)**:
   - Ships with **14 battle-tested rules (`v1.0.0`)**: 7 programmatic guards (`R01–R07`) + 7 clinical adversarial criteria (`C01–C07`).
   - Toggle rules on/off, edit regex or clinical criteria live, track cumulative hit counts and version history, and import/export JSON rulebooks across teams.
6. **Certified NTP Package Export (`⑤ 认证语料导出`)**:
   - Exports strictly human-approved items with aligned ChatML system prefixes, verified `meta.n_total / meta.n_units` consistency, **SHA-256** content fingerprint, publication-grade **Markdown Audit Report**, and **Quarantine Registry JSON**.

---

## Quickstart (Zero Dependencies — Python 3.9+ Only)

```bash
git clone https://github.com/sumsliu/med-ntp-curator.git
cd med-ntp-curator
python3 server.py
```

Then open **http://127.0.0.1:18765** in your browser.

### Optional: Build a Self-Contained macOS Apple Silicon `.app` Shortcut

```bash
python3 scripts/build_macos_app.py
# Outputs dist/MedCurator.app and dist/MedCurator_macOS_arm64.zip
```

### Optional Environment Variables
- `MEDCURATOR_PORT` (default `18765`)
- `MEDCURATOR_DATA_DIR` (default `./data`, or `~/Library/Application Support/MedCurator` when launched from the macOS `.app`)

---

## Project Structure

```text
med-ntp-curator/
├── server.py                  # Zero-dependency ThreadingHTTPServer + dynamic rulebook API
├── hardguards.py              # OpenFDA/PubMed safe fetchers, guards & SHA-256 exporter
├── rulebook.py                # Versioned living rulebook manager (14 default rules)
├── static/
│   └── index.html             # Single-page editorial clinical studio UI
├── scripts/
│   └── build_macos_app.py     # Native Apple Silicon arm64 macOS .app builder
├── LICENSE                    # MIT License
└── README.md
```

---

## Contributing New Cleaning Rules

You can export your evolved `medcurator_rules_v*.json` directly from the UI and open a Pull Request adding new generalizable clinical safety rules (with public FDA/DailyMed/PubMed provenance) to `rulebook.py`.

## License

Released under the [MIT License](LICENSE).
