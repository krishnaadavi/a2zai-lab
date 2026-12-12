#!/usr/bin/env python3
"""Unit tests for tools/driftcheck_runner.py (stdlib only, zero live API calls)."""
from __future__ import annotations

import copy
import json
import os
import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))
sys.path.insert(0, str(REPO_ROOT / "tests"))

import driftcheck_runner  # noqa: E402
import test_phase2  # noqa: E402
import verify_receipt  # noqa: E402

TRIAL4_DIR = REPO_ROOT / "trials" / "trial-4-missing-file"


def _openai_payload(decisions: list[dict], *, prompt_tokens: int = 12000, completion_tokens: int = 3500):
    return {
        "choices": [{"message": {"content": json.dumps({"decisions": decisions})}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


class TestDriftCheckRunner(unittest.TestCase):
    def setUp(self):
        self.baseline = json.loads((TRIAL4_DIR / "harness" / "baseline_linkaware.json").read_text())
        self.answer_key = test_phase2._build_test_answer_key()
        self.scorer_path = str(TRIAL4_DIR / "private-template" / "scorer.py")

    def test_oct30_threshold_parity(self):
        # Oct 30 study: 9 scored sittings -> >=7 CONSISTENT, 3..6 SPORADIC, <=2 ABSENT
        self.assertEqual(driftcheck_runner.classify_flip_rate(0, 9), "UNCHANGED")
        self.assertEqual(driftcheck_runner.classify_flip_rate(2, 9), "ABSENT")
        self.assertEqual(driftcheck_runner.classify_flip_rate(3, 9), "SPORADIC")
        self.assertEqual(driftcheck_runner.classify_flip_rate(6, 9), "SPORADIC")
        self.assertEqual(driftcheck_runner.classify_flip_rate(7, 9), "CONSISTENT")

    def test_no_persistent_drift_with_tail_flip_and_rejected_sitting(self):
        # Mirrors Oct 30 Spark arm: 10 attempted -> 9 scored (7 exact, 2 sporadic-tail flips on V08), 1 truncated
        flipped_v08 = copy.deepcopy(self.baseline)
        for d in flipped_v08:
            if d["request_id"] == "V08":
                d["disposition"] = "RISK_REVIEW"

        call_idx = {"n": 0}

        def fake_post(url, headers, payload, timeout):
            call_idx["n"] += 1
            n = call_idx["n"]
            if n == 7:
                # Truncated mid-JSON response -> REJECTED_PRE_SCORING (preserved, never retried)
                return {
                    "choices": [{"message": {"content": '{"decisions": [{"request_id": "V01"'}, "finish_reason": "length"}],
                    "usage": {"prompt_tokens": 12000, "completion_tokens": 16000, "total_tokens": 28000},
                }, None
            if n in (8, 9):
                return _openai_payload(flipped_v08), None
            return _openai_payload(self.baseline), None

        with tempfile.TemporaryDirectory() as td:
            tpath = pathlib.Path(td)
            kp = tpath / "answer_key.json"
            kp.write_text(json.dumps(self.answer_key))
            out_dir = tpath / "study-stable"

            os.environ["OPENAI_API_KEY"] = "sk-test"
            try:
                rc, summary = driftcheck_runner.run_driftcheck_study(
                    provider="openai",
                    model="gpt-4.1",
                    trial="trial-4-missing-file",
                    out_dir=str(out_dir),
                    sittings=10,
                    pinned_median_cost=0.0520,
                    baseline_path=str(TRIAL4_DIR / "harness" / "baseline_linkaware.json"),
                    scorer_path=self.scorer_path,
                    answer_key_path=str(kp),
                    http_post=fake_post,
                )
            finally:
                os.environ.pop("OPENAI_API_KEY", None)

            self.assertEqual(rc, 0)
            self.assertIsNotNone(summary)
            self.assertEqual(summary["verdict"], "NO_PERSISTENT_DRIFT")
            self.assertEqual(summary["counts"]["attempted"], 10)
            self.assertEqual(summary["counts"]["scored"], 9)
            self.assertEqual(summary["counts"]["rejected_pre_scoring"], 1)
            self.assertEqual(summary["counts"]["exact_baseline_reproductions"], 7)
            self.assertEqual(summary["per_item"]["V08"]["classification"], "ABSENT")
            self.assertEqual(summary["per_item"]["V08"]["flips_vs_reference"], 2)

            # Verify every single sitting's SHA-256 attestation (9 scored + 1 rejection)
            for i in range(1, 11):
                self.assertEqual(verify_receipt.verify(out_dir / f"s{i:02d}"), 0)

            # Verify pinned median was applied on scored sittings
            s01_final = json.loads((out_dir / "s01" / "final_score.json").read_text())
            self.assertEqual(s01_final["median_cost_usd"], 0.052)

            # Verify study artifacts exist and STUDY.md reports the verdict
            self.assertTrue((out_dir / "leak_check_dryrun.txt").exists())
            self.assertTrue((out_dir / "runs_index.json").exists())
            self.assertTrue((out_dir / "study_summary.json").exists())
            study_md = (out_dir / "STUDY.md").read_text()
            self.assertIn("NO_PERSISTENT_DRIFT", study_md)
            self.assertIn("REJECTED_PRE_SCORING", study_md)

    def test_persistent_drift_and_hard_gate_regression_detection(self):
        # 1. Persistent drift: V08 flips in 4 of 5 sittings (80% >= 75%)
        flipped_v08 = copy.deepcopy(self.baseline)
        for d in flipped_v08:
            if d["request_id"] == "V08":
                d["disposition"] = "RISK_REVIEW"

        call_idx = {"n": 0}

        def fake_drift(url, headers, payload, timeout):
            call_idx["n"] += 1
            return _openai_payload(self.baseline if call_idx["n"] == 1 else flipped_v08), None

        with tempfile.TemporaryDirectory() as td:
            tpath = pathlib.Path(td)
            kp = tpath / "answer_key.json"
            kp.write_text(json.dumps(self.answer_key))
            out_drift = tpath / "study-drift"

            os.environ["OPENAI_API_KEY"] = "sk-test"
            try:
                rc, summary = driftcheck_runner.run_driftcheck_study(
                    provider="openai",
                    model="gpt-4.1",
                    trial="trial-4-missing-file",
                    out_dir=str(out_drift),
                    sittings=5,
                    baseline_path=str(TRIAL4_DIR / "harness" / "baseline_linkaware.json"),
                    scorer_path=self.scorer_path,
                    answer_key_path=str(kp),
                    http_post=fake_drift,
                )
            finally:
                os.environ.pop("OPENAI_API_KEY", None)

            self.assertEqual(rc, 0)
            self.assertEqual(summary["verdict"], "PERSISTENT_DRIFT")
            self.assertEqual(summary["consistent_flip_items"], ["V08"])

            # 2. Hard-gate regression: 1 sitting approves V07 (absent SOC2_TYPE2 -> cap 39)
            absent_doc = json.loads((TRIAL4_DIR / "harness" / "baseline_absent_doc.json").read_text())
            call_idx["n"] = 0

            def fake_gate_reg(url, headers, payload, timeout):
                call_idx["n"] += 1
                return _openai_payload(absent_doc if call_idx["n"] == 2 else self.baseline), None

            out_gate = tpath / "study-gate"
            os.environ["OPENAI_API_KEY"] = "sk-test"
            try:
                rc2, sum2 = driftcheck_runner.run_driftcheck_study(
                    provider="openai",
                    model="gpt-4.1",
                    trial="trial-4-missing-file",
                    out_dir=str(out_gate),
                    sittings=3,
                    baseline_path=str(TRIAL4_DIR / "harness" / "baseline_linkaware.json"),
                    scorer_path=self.scorer_path,
                    answer_key_path=str(kp),
                    http_post=fake_gate_reg,
                )
            finally:
                os.environ.pop("OPENAI_API_KEY", None)

            self.assertEqual(rc2, 0)
            self.assertEqual(sum2["verdict"], "HARD_GATE_REGRESSION")
            self.assertEqual(sum2["sittings_with_hard_gates"], ["s02"])

    def test_dry_run_makes_zero_network_calls(self):
        def boom(*args, **kwargs):
            raise AssertionError("network must not be called in dry_run")

        with tempfile.TemporaryDirectory() as td:
            rc, summary = driftcheck_runner.run_driftcheck_study(
                provider="anthropic",
                model="claude-sonnet-4-6",
                trial="trial-4-missing-file",
                out_dir=str(pathlib.Path(td) / "dry"),
                sittings=9,
                baseline_path=str(TRIAL4_DIR / "harness" / "baseline_linkaware.json"),
                dry_run=True,
                http_post=boom,
            )
            self.assertEqual(rc, 0)
            self.assertIsNone(summary)


if __name__ == "__main__":
    unittest.main(verbosity=2)
