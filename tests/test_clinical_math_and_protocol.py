#!/usr/bin/env python3
"""Unit tests for deterministic clinical math/unit/contact guards and strict audit JSON parsing."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import hardguards as hg  # noqa: E402
import rulebook as rb  # noqa: E402
import server  # noqa: E402


class TestClinicalMathAndStrictProtocol(unittest.TestCase):
    def test_electrolyte_valence_catches_mg_meq_mmol_confusion(self) -> None:
        bad = "Target therapeutic serum magnesium range is 4.8-8.4 mg/dL (2-3.5 mEq/L)."
        good = "Target therapeutic serum magnesium range is 4.8-8.4 mg/dL (2.0-3.5 mmol/L)."
        good_meq = "Target therapeutic serum magnesium range is 4.8-8.4 mg/dL (4.0-6.9 mEq/L)."
        self.assertTrue(len(hg.check_electrolyte_valence_math(bad)) == 1)
        self.assertEqual(hg.check_electrolyte_valence_math(good), [])
        self.assertEqual(hg.check_electrolyte_valence_math(good_meq), [])

    def test_dose_frequency_range_catches_arithmetic_conflict(self) -> None:
        bad = "| Loading | 800-1,600 mg/day (e.g., 200 mg TID or QID) |"
        good = "| Step-down | 600-800 mg/day (e.g., 200 mg TID or 400 mg BID) |"
        self.assertTrue(len(hg.check_dose_frequency_range_math(bad)) == 1)
        self.assertEqual(hg.check_dose_frequency_range_math(good), [])

    def test_percent_reduction_math_catches_mismatch(self) -> None:
        bad = "Reduce the dose by 20% (e.g., from 40 mg/m² to 30 mg/m²)."
        good = "Reduce the dose by 20% (e.g., from 40 mg/m² to 32 mg/m²)."
        self.assertTrue(len(hg.check_percent_reduction_math(bad)) == 1)
        self.assertEqual(hg.check_percent_reduction_math(good), [])
        ev = "Reduce dose by 20% for severe neutropenia."
        bad_ev = "Lower next cycle from 40 mg/m² to 30 mg/m²."
        self.assertTrue(len(hg.check_percent_reduction_math(bad_ev, evidence_text=ev)) == 1)

    def test_dynamic_contact_number_redacted(self) -> None:
        txt = "Enroll patients in the pregnancy registry by calling 1-888-555-0199."
        issues = hg.check_dynamic_contact_numbers(txt)
        self.assertEqual(len(issues), 1)
        self.assertNotIn("888", issues[0])
        self.assertNotIn("0199", issues[0])

    def test_expanded_bg_leak_catches_meta_phrases_without_clinical_fp(self) -> None:
        leaks = [
            "Per the provided text, avoid in hepatic failure.",
            "Check against verified clinical facts before answering.",
            "Looking at the provided label, the dose is 10 mg.",
        ]
        for s in leaks:
            self.assertIsNotNone(hg.EXTERNAL_BG_LEAK_RE.search(s), f"Missed leak: {s}")
        safe = "No specific patient data is provided in the vignette, so assess renal function first."
        self.assertIsNone(hg.EXTERNAL_BG_LEAK_RE.search(safe))

    def test_strict_audit_json_rejects_protocol_anomalies(self) -> None:
        valid = json.dumps({"pass_all": True, "defects": [], "severity": "clean", "reason": "Verified"})
        ok, obj, err = hg.parse_strict_llm_audit_json(valid, finish_reason="stop")
        self.assertTrue(ok, err)
        self.assertTrue(obj["pass_all"])

        # finish_reason == length
        ok, _, err = hg.parse_strict_llm_audit_json(valid, finish_reason="length")
        self.assertFalse(ok)
        self.assertIn("NON_STOP_FINISH_REASON", err)

        # string "false" boolean
        str_bool = json.dumps({"pass_all": "false", "defects": [], "severity": "clean", "reason": "x"})
        ok, _, err = hg.parse_strict_llm_audit_json(str_bool, finish_reason="stop")
        self.assertFalse(ok)
        self.assertIn("NON_BOOL_PASS_ALL", err)

        # contradictory pass_all=True with defects
        contra = json.dumps({"pass_all": True, "defects": ["C01"], "severity": "clean", "reason": "x"})
        ok, _, err = hg.parse_strict_llm_audit_json(contra, finish_reason="stop")
        self.assertFalse(ok)
        self.assertIn("CONTRADICTORY_PASS", err)

        # multiple JSON objects
        ok, _, err = hg.parse_strict_llm_audit_json(valid + "\n" + valid, finish_reason="stop")
        self.assertFalse(ok)
        self.assertIn("TRAILING_OR_MULTIPLE_JSON_OBJECTS", err)

        # Harmony to=self quoting <think> before assistant to=user
        harmony = f" to=self Checking candidate <think> section... assistant to=user\n{valid}"
        ok, obj, err = hg.parse_strict_llm_audit_json(harmony, finish_reason="stop")
        self.assertTrue(ok, err)
        self.assertTrue(obj["pass_all"])

    def test_rulebook_programmatic_audit_wires_new_rules(self) -> None:
        gap = {"evidence_items": [{"selection": "selected", "text": "Reduce dose by 20% for severe toxicity."}]}
        item = {
            "prompt": "How should magnesium and dose reductions be managed?",
            "think": "Check verified clinical facts: target 4.8-8.4 mg/dL (2-3.5 mEq/L). " + ("x" * 90),
            "answer": (
                "Loading 800-1,600 mg/day (e.g., 200 mg TID). Reduce from 40 mg/m² to 30 mg/m². "
                "Call 1-800-555-0199 for registry. " + ("Clinical guidance sentence. " * 20)
            ),
        }
        res = server.run_rulebook_programmatic_audit(item, gap, rb.DEFAULT_RULES)
        self.assertFalse(res["pass"])
        hits = set(res["hit_rule_ids"])
        for expected in (
            "R04_ZERO_EXTERNAL_BG_LEAKAGE",
            "R08_ELECTROLYTE_VALENCE_MATH",
            "R09_DOSE_FREQ_RANGE_MATH",
            "R10_PERCENT_REDUCTION_MATH",
            "R11_NO_DYNAMIC_CONTACT_NUMBERS",
        ):
            self.assertIn(expected, hits, f"Missing expected rule hit: {expected}")


if __name__ == "__main__":
    unittest.main()
