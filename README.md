# MedCurator — Clinical NTP Knowledge Curation & Adversarial Rulebook Studio

**MedCurator** is a lightweight, zero-dependency, open-source desktop & web workbench designed specifically for **clinical knowledge retrieval, multi-format data curation, rule-based and model-assisted checks, and human-in-the-loop quarantine** prior to medical LLM Next-Token Prediction (NTP) training.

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
2. **Retrieve and select materials (检索与选用)**. Edit the PubMed query or add a manual excerpt with a title, HTTP(S) link and section or version. Saving a manual entry stores the supplied text locally without fetching its URL. Searches preserve manual entries.
   - PubMed results are abstracts. The parser decodes entities and the interface displays the result as text.
   - OpenFDA results are label excerpts. Inspect the record version, retrieved sections, missing fields, omitted fields and local clipping before selecting a source. A missing field does not establish that a section is absent from the original label.
3. **Draft generation (生成草稿)**. Explicitly select relevant materials to use in offline drafts or model requests. Each draft retains a snapshot of the selected text and source metadata. Selecting material records relevance only.
4. **Checks and medical review (审计与复核台)**. Compare each draft with its snapshot. Only an explicit individual review can release a sample. Automated checks and bulk actions cannot grant medical approval. Editing reviewed content requires another review.
5. **Living Versioned Cleaning Rulebook (`★ 清洗规则库`)**:
   - Ships with **14 battle-tested rules (`v1.0.0`)**: 7 programmatic guards (`R01–R07`) + 7 clinical adversarial criteria (`C01–C07`).
   - Toggle rules on/off, edit regex or clinical criteria live, track cumulative hit counts and version history, and import/export JSON rulebooks across teams.
6. **Export (语料导出)**. Only released samples with matching content and current sources qualify. Changing or withdrawing a selection invalidates linked drafts even if the original selection is restored. Generate new drafts and review them individually. Legacy records remain readable, but items lacking full source snapshots or medical review records do not qualify. An empty NTP download returns HTTP 409.

The export count is computed from eligible items. The package contains ChatML prefixes and a SHA-256 fingerprint of the item list. These fields describe packaging and do not verify medical accuracy.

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

## Offline regression tests

Run `python3 -B -m unittest discover -s tests -v` from the repository root. Tests use synthetic fixtures, temporary workspaces and ephemeral loopback ports. They stub all external requests and model calls.

If Playwright and Chromium are already available, run `python3 -B tests/browser_offline.py [path-to-Chromium]` for the optional offline UI walkthrough and viewport checks. The app and standard tests do not require these tools.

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
