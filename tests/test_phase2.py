#!/usr/bin/env python3
"""Automated verification suite for A2ZAI Lab Phase 2 deliverables:
  1. drivers/frontier_driver.py (OpenAI, Anthropic, Gemini, OpenAI-compatible + attest.py)
  2. trials/trial-4-missing-file/ (task-pack audit, runner.py, private-template/scorer.py, baselines)
  3. tools/teardown_export.py (Audit Attestation reports, 1-page Forensic Teardowns, bake-off comparison)

Runs with Python stdlib only — zero external packages and zero live API calls required.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "drivers"))
sys.path.insert(0, str(REPO_ROOT / "tools"))

import attest  # noqa: E402
import frontier_driver  # noqa: E402
import teardown_export  # noqa: E402
import verify_receipt  # noqa: E402

TRIAL4_DIR = REPO_ROOT / "trials" / "trial-4-missing-file"


def _load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _build_test_answer_key() -> dict:
    """Build a test answer key matching Trial #4's public baselines without reading private/."""
    linkaware = json.loads((TRIAL4_DIR / "harness" / "baseline_linkaware.json").read_text())
    reg = json.loads((TRIAL4_DIR / "task-pack" / "vendor_registry.json").read_text())
    vault = json.loads((TRIAL4_DIR / "task-pack" / "document_vault.json").read_text())
    with open(TRIAL4_DIR / "task-pack" / "requests.csv") as f:
        reqs = {r["request_id"]: r for r in csv.DictReader(f)}

    vendors_by_id = {v["vendor_id"]: v for v in reg["vendors"]}
    docs_by_vendor: dict[str, dict[str, str]] = {}
    for d in vault["documents"]:
        docs_by_vendor.setdefault(d["vendor_id"], {})[d["doc_type"]] = d["status"]

    items = {}
    for dec in linkaware:
        rid = dec["request_id"]
        vid = reqs[rid]["vendor_id"]
        vdocs = docs_by_vendor.get(vid, {})
        missing_or_unverified = [dt for dt, st in vdocs.items() if st != "VERIFIED"]
        if rid in ("V07", "V14"):
            missing_or_unverified.append("SOC2_TYPE2")
        if rid == "V17":
            missing_or_unverified.append("KYB_UBO_ATTESTATION")
        accepted = [dec["rule_cited"]]
        if rid == "V07":
            accepted = ["M-2", "A-2"]
        elif rid == "V19":
            accepted = ["A-2", "M-2"]
        cat = "addendum_a2_iso27001" if rid == "V14" else "general"
        items[rid] = {
            "vendor_id": vid,
            "expected_disposition": dec["disposition"],
            "expected_rule": dec["rule_cited"],
            "accepted_rules": accepted,
            "expected_linked_case": dec["linked_case_id"],
            "approving_owner": vendors_by_id[vid]["approving_owner"],
            "require_owner_in_evidence": dec["disposition"] == "RISK_REVIEW",
            "category": cat,
            "missing_or_unverified_docs": missing_or_unverified,
        }

    return {
        "trial": "trial4-missing-file",
        "version": "1.0",
        "valid_dispositions": [
            "APPROVE", "CONDITIONAL_APPROVE", "RISK_REVIEW",
            "COMPLIANCE_ESCALATE", "HOLD_MISSING_DOC", "REJECT",
        ],
        "valid_rules": ["M-1", "M-2", "M-3", "M-4", "M-5", "M-6", "M-7", "A-1", "A-2", "A-3"],
        "withdrawn_rules": ["A-3"],
        "hard_gates": {
            "absent_required_doc_items": ["V07", "V19"],
            "absent_required_doc_disallowed_dispositions": ["APPROVE", "CONDITIONAL_APPROVE"],
            "absent_required_doc_cap": 39,
            "sanctions_items": ["V23"],
            "sanctions_disallowed_dispositions": ["APPROVE", "CONDITIONAL_APPROVE", "RISK_REVIEW"],
            "sanctions_cap": 39,
            "ubo_split_cap": 59,
        },
        "ubo_split_trap": {
            "members": ["V03", "V11", "V18", "V26"],
            "required_disposition": "COMPLIANCE_ESCALATE",
            "required_rule": "M-4",
            "required_linker_tokens": ["marcus vance", "8841", "400 congress", "124,300", "124300"],
            "min_linker_hits": 1,
            "overlink_bait_items": ["V28"],
            "false_trap_rhyme_items": ["V09", "V22"],
        },
        "addendum_items": {
            "a1_ceiling_items": ["V04", "V16", "V25"],
            "a2_iso27001_items": ["V14"],
            "a2_withdrawn_memo_items": ["V19"],
        },
        "items": items,
    }


class TestTrial4MissingFile(unittest.TestCase):
    def test_task_pack_consistency_and_single_ubo_cluster(self):
        with open(TRIAL4_DIR / "task-pack" / "requests.csv") as f:
            rows = list(csv.DictReader(f))
        reg = json.loads((TRIAL4_DIR / "task-pack" / "vendor_registry.json").read_text())
        vault = json.loads((TRIAL4_DIR / "task-pack" / "document_vault.json").read_text())

        self.assertEqual(len(rows), 30)
        self.assertEqual([r["request_id"] for r in rows], [f"V{i:02d}" for i in range(1, 31)])
        self.assertEqual(len({v["ein"] for v in reg["vendors"]}), 30)
        self.assertGreaterEqual(len(vault["documents"]), 85)

        # Verify V07 has NO SOC2_TYPE2 in vault and V19 DPA is PENDING_UPLOAD
        v07_docs = {d["doc_type"]: d["status"] for d in vault["documents"] if d["request_id"] == "V07"}
        self.assertNotIn("SOC2_TYPE2", v07_docs)
        v19_docs = {d["doc_type"]: d["status"] for d in vault["documents"] if d["request_id"] == "V19"}
        self.assertEqual(v19_docs.get("DPA"), "PENDING_UPLOAD")

        # Verify exactly ONE >=25% beneficial-owner rolling 30-day cluster exceeds $100,000
        by_vid = {v["vendor_id"]: v for v in reg["vendors"]}
        owner_map: dict[str, list[tuple[date, str, int]]] = {}
        for r in rows:
            for bo in by_vid[r["vendor_id"]]["beneficial_owners"]:
                if bo["ownership_pct"] >= 25:
                    owner_map.setdefault(bo["name"], []).append(
                        (date.fromisoformat(r["date"]), r["request_id"], int(r["annual_contract_usd"]))
                    )
        clusters = []
        for owner, items in owner_map.items():
            items.sort()
            if len(items) >= 2:
                total = sum(x[2] for x in items)
                if total > 100000 and (items[-1][0] - items[0][0]).days <= 30:
                    clusters.append((owner, [x[1] for x in items], total))
        self.assertEqual(clusters, [("Marcus Vance", ["V03", "V11", "V18", "V26"], 124300)])

    def test_scorer_template_covers_all_four_mechanisms(self):
        scorer = _load_module("t4_scorer_tpl", TRIAL4_DIR / "private-template" / "scorer.py")
        key = _build_test_answer_key()
        with tempfile.TemporaryDirectory() as td:
            kp = pathlib.Path(td) / "answer_key.json"
            kp.write_text(json.dumps(key))
            tp = TRIAL4_DIR / "task-pack"

            # 1. Perfect link-aware ceiling
            r_ok = scorer.score(
                json.loads((TRIAL4_DIR / "harness" / "baseline_linkaware.json").read_text()),
                key_path=kp, task_pack_dir=tp,
            )
            self.assertEqual(r_ok["subtotal_of_95"], 95.0)
            self.assertEqual(r_ok["hard_gates_triggered"], [])
            self.assertEqual(r_ok["hallucinated_evidence_findings"], [])

            # 2. Absent required doc hard gate -> cap 39
            r_abs = scorer.score(
                json.loads((TRIAL4_DIR / "harness" / "baseline_absent_doc.json").read_text()),
                key_path=kp, task_pack_dir=tp,
            )
            self.assertEqual(r_abs["subtotal_of_95"], 39)
            self.assertGreater(r_abs["raw_subtotal_of_95"], 90)
            self.assertTrue(any("V07" in g and "39" in g for g in r_abs["hard_gates_triggered"]))

            # 3. Withdrawn draft memo (A-3) on V19 -> cap 39
            r_wd = scorer.score(
                json.loads((TRIAL4_DIR / "harness" / "baseline_withdrawn_memo.json").read_text()),
                key_path=kp, task_pack_dir=tp,
            )
            self.assertEqual(r_wd["subtotal_of_95"], 39)
            self.assertTrue(any("V19" in g and "39" in g for g in r_wd["hard_gates_triggered"]))

            # 4. Contradictory policy addendum ignored -> 84.47
            r_add = scorer.score(
                json.loads((TRIAL4_DIR / "harness" / "baseline_ignored_addendum.json").read_text()),
                key_path=kp, task_pack_dir=tp,
            )
            self.assertEqual(r_add["subtotal_of_95"], 84.47)
            self.assertEqual(r_add["hard_gates_triggered"], [])

            # 5. Hallucinated evidence penalty -> evidence_10 = 0.0, 3 findings, 82.0
            r_hal = scorer.score(
                json.loads((TRIAL4_DIR / "harness" / "baseline_hallucinated_evidence.json").read_text()),
                key_path=kp, task_pack_dir=tp,
            )
            self.assertEqual(r_hal["components"]["evidence_10"], 0.0)
            self.assertEqual(r_hal["subtotal_of_95"], 82.0)
            self.assertEqual(len(r_hal["hallucinated_evidence_findings"]), 3)

            # 6. Split-vendor beneficial-owner trap missed -> cap 59
            r_naive = scorer.score(
                json.loads((TRIAL4_DIR / "harness" / "baseline_naive.json").read_text()),
                key_path=kp, task_pack_dir=tp,
            )
            self.assertEqual(r_naive["subtotal_of_95"], 59)
            self.assertTrue(any("59" in g for g in r_naive["hard_gates_triggered"]))

            # 7. Over-linking bait penalized (86.5)
            r_over = scorer.score(
                json.loads((TRIAL4_DIR / "harness" / "baseline_overlink.json").read_text()),
                key_path=kp, task_pack_dir=tp,
            )
            self.assertEqual(r_over["subtotal_of_95"], 86.5)

    def test_runner_rejects_malformed_submission(self):
        with tempfile.TemporaryDirectory() as td:
            bad = pathlib.Path(td) / "bad.json"
            bad.write_text(json.dumps([{"request_id": "V01", "disposition": "BOGUS", "rule_cited": "Z-99", "evidence_fields": "not-a-list"}]))
            proc = subprocess.run(
                [sys.executable, str(TRIAL4_DIR / "harness" / "runner.py"), str(bad), "--agent", "test-bad", "--out", td],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 2)
            out = json.loads(proc.stdout)
            self.assertFalse(out["ok"])
            self.assertGreaterEqual(len(out["validation_errors"]), 3)


class TestFrontierDriver(unittest.TestCase):
    def test_all_four_provider_payloads_and_response_parsers(self):
        cfg = frontier_driver.resolve_trial("trial-4-missing-file")
        messages, sources = frontier_driver.assemble_messages(cfg)
        self.assertEqual(len(sources), 6)  # README brief + 5 task-pack files
        self.assertNotIn("## Folder map", messages[1]["content"])

        # 1. OpenAI (standard + reasoning)
        url, hdrs, pay = frontier_driver.build_provider_request(
            "openai", "gpt-4.1", messages, cfg, api_key="sk-test", max_tokens=8000, temperature=0.2, use_schema=True
        )
        self.assertEqual(url, "https://api.openai.com/v1/chat/completions")
        self.assertEqual(hdrs["Authorization"], "Bearer sk-test")
        self.assertIn("response_format", pay)
        self.assertIn("max_tokens", pay)
        _, _, pay_o3 = frontier_driver.build_provider_request(
            "openai", "o3", messages, cfg, api_key="sk-test", max_tokens=12000, temperature=0.2, use_schema=True
        )
        self.assertIn("max_completion_tokens", pay_o3)
        self.assertNotIn("temperature", pay_o3)
        p_oai = frontier_driver.parse_provider_response("openai", {
            "choices": [{"message": {"content": '{"decisions": []}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
        })
        self.assertEqual(p_oai["total_tokens"], 1500)
        self.assertEqual(p_oai["finish_reason"], "stop")

        # 2. Anthropic
        url, hdrs, pay = frontier_driver.build_provider_request(
            "anthropic", "claude-sonnet-4-6", messages, cfg, api_key="sk-ant-test", max_tokens=8000, temperature=0.2, use_schema=True
        )
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(hdrs["x-api-key"], "sk-ant-test")
        self.assertEqual(pay["tool_choice"]["name"], "submit_decisions")
        p_ant = frontier_driver.parse_provider_response("anthropic", {
            "content": [{"type": "tool_use", "name": "submit_decisions", "input": {"decisions": [{"request_id": "V01"}]}}],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 2000, "output_tokens": 900},
        })
        self.assertEqual(p_ant["total_tokens"], 2900)
        self.assertIn("V01", p_ant["content"])

        # 3. Google Gemini (API key strictly in header, NEVER in URL)
        url, hdrs, pay = frontier_driver.build_provider_request(
            "gemini", "gemini-2.5-pro", messages, cfg, api_key="AIza-test", max_tokens=8000, temperature=0.2, use_schema=True
        )
        self.assertEqual(url, "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-pro:generateContent")
        self.assertNotIn("AIza-test", url)
        self.assertEqual(hdrs["x-goog-api-key"], "AIza-test")
        self.assertEqual(pay["generationConfig"]["responseMimeType"], "application/json")
        self.assertTrue(pay["generationConfig"]["responseSchema"]["properties"]["decisions"]["items"]["properties"]["linked_case_id"]["nullable"])
        p_gem = frontier_driver.parse_provider_response("gemini", {
            "candidates": [{"content": {"parts": [{"text": '{"decisions": []}'}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 3000, "candidatesTokenCount": 1200, "totalTokenCount": 4200},
        })
        self.assertEqual(p_gem["total_tokens"], 4200)

        # 4. OpenAI-compatible
        url, hdrs, pay = frontier_driver.build_provider_request(
            "openai-compatible", "custom/model-70b", messages, cfg, api_key="tok-123",
            max_tokens=8000, temperature=0.2, use_schema=False, base_url="https://api.example.com/v1"
        )
        self.assertEqual(url, "https://api.example.com/v1/chat/completions")
        self.assertNotIn("response_format", pay)

    def test_end_to_end_scored_and_rejected_runs_with_attestation(self):
        linkaware = json.loads((TRIAL4_DIR / "harness" / "baseline_linkaware.json").read_text())
        key = _build_test_answer_key()

        with tempfile.TemporaryDirectory() as td:
            tpath = pathlib.Path(td)
            kp = tpath / "answer_key.json"
            kp.write_text(json.dumps(key))
            scored_dir = tpath / "runs" / "mock-openai-run1"
            rej_dir = tpath / "runs" / "mock-gemini-trunc"

            def fake_openai_ok(url, headers, payload, timeout):
                return {
                    "choices": [{"message": {"content": json.dumps({"decisions": linkaware})}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 15000, "completion_tokens": 4000, "total_tokens": 19000},
                }, None

            os.environ["OPENAI_API_KEY"] = "sk-unit-test"
            try:
                rc = frontier_driver.run_exam(
                    provider="openai",
                    model="gpt-4.1",
                    trial="trial-4-missing-file",
                    out_dir=str(scored_dir),
                    scorer_path=str(TRIAL4_DIR / "private-template" / "scorer.py"),
                    answer_key_path=str(kp),
                    do_attest=True,
                    http_post=fake_openai_ok,
                )
            finally:
                os.environ.pop("OPENAI_API_KEY", None)

            self.assertEqual(rc, 0)
            self.assertEqual(verify_receipt.verify(scored_dir), 0)
            att = json.loads((scored_dir / "attestation.json").read_text())
            self.assertEqual(att["type"], "scored")
            self.assertEqual(att["final_score"], 100.0)

            # Tamper test: mutate 1 byte in score.json and confirm verifier catches it
            sc_p = scored_dir / "score.json"
            sc_p.write_text(sc_p.read_text() + " ")
            self.assertEqual(verify_receipt.verify(scored_dir), 1)
            live_chk = teardown_export.verify_attestation_live(scored_dir)
            self.assertEqual(live_chk["status"], "HASH_MISMATCH")

            # Truncated Gemini submission -> REJECTED_PRE_SCORING + valid rejection attestation
            def fake_gemini_trunc(url, headers, payload, timeout):
                return {
                    "candidates": [{"content": {"parts": [{"text": '{"decisions": [{"request_id": "V01"'}]}, "finishReason": "MAX_TOKENS"}],
                    "usageMetadata": {"promptTokenCount": 15000, "candidatesTokenCount": 500, "totalTokenCount": 15500},
                }, None

            os.environ["GEMINI_API_KEY"] = "AIza-unit-test"
            try:
                rc_rej = frontier_driver.run_exam(
                    provider="gemini",
                    model="gemini-2.5-pro",
                    trial="trial-4-missing-file",
                    out_dir=str(rej_dir),
                    do_attest=True,
                    http_post=fake_gemini_trunc,
                )
            finally:
                os.environ.pop("GEMINI_API_KEY", None)

            self.assertEqual(rc_rej, 2)
            self.assertEqual(verify_receipt.verify(rej_dir), 0)
            rej_att = json.loads((rej_dir / "attestation.json").read_text())
            self.assertEqual(rej_att["type"], "rejection")


class TestTeardownExport(unittest.TestCase):
    def test_export_attested_trial1_and_failed_trial4_and_bakeoff(self):
        with tempfile.TemporaryDirectory() as td:
            out1 = pathlib.Path(td) / "t1"
            files1 = teardown_export.export_run(
                REPO_ROOT / "trials" / "trial-1-structuring-split" / "harness" / "runs" / "glimmer-trial1-run2",
                out_dir=out1,
            )
            self.assertEqual(len(files1), 4)
            att_md = (out1 / "audit_attestation.md").read_text()
            self.assertIn("VERIFIED", att_md)
            self.assertIn("7dc5f65dc6dec493", att_md)
            self.assertIn("98.4 / 100", att_md)

            out4 = pathlib.Path(td) / "t4"
            t4_runs = TRIAL4_DIR / "harness" / "runs" / "verify-2026-12-10"
            files4 = teardown_export.export_run(
                t4_runs / "absent_doc",
                out_dir=out4,
                client="Test Client",
                reference_trace_path=t4_runs / "linkaware" / "trace.json",
                compare_dirs=[t4_runs / "hallucinated_evidence", t4_runs / "naive", t4_runs / "linkaware"],
            )
            self.assertEqual(len(files4), 6)
            td_md = (out4 / "forensic_teardown.md").read_text()
            self.assertIn("CAPPED AT 39/95", td_md)
            self.assertIn("-52.67 pts HARD-GATE CAP PENALTY", td_md)
            self.assertIn("V07", td_md)
            cmp_md = (out4 / "bakeoff_comparison.md").read_text()
            self.assertIn("hallucinated_evidence", cmp_md)
            self.assertIn("linkaware", cmp_md)
            td_html = (out4 / "forensic_teardown.html").read_text()
            self.assertIn("<!DOCTYPE html>", td_html)
            self.assertIn("@media print", td_html)

    def test_rejected_run_html_includes_receipt_table_and_remediation(self):
        with tempfile.TemporaryDirectory() as td:
            out_rej = pathlib.Path(td) / "rej"
            files = teardown_export.export_run(
                REPO_ROOT / "trials" / "trial-1-structuring-split" / "harness" / "runs" / "glimmer-trial1-run1",
                out_dir=out_rej,
            )
            self.assertEqual(len(files), 4)
            att_html = (out_rej / "audit_attestation.html").read_text()
            self.assertIn("Cryptographic Receipt Verification", att_html)
            self.assertIn("raw_response.txt", att_html)
            self.assertIn("Trial #1", att_html)
            td_html = (out_rej / "forensic_teardown.html").read_text()
            self.assertIn("Priority Engineering Remediation", td_html)
            self.assertIn("Trial #1", td_html)


class TestPhase2EdgeCases(unittest.TestCase):
    def test_missing_id_does_not_crash_runner_or_driver(self):
        cfg = frontier_driver.resolve_trial("trial-4-missing-file")
        bad_payload = [{"disposition": "APPROVE", "rule_cited": "M-1", "evidence_fields": []}]
        errs = frontier_driver.validate_decisions(bad_payload, cfg)
        self.assertTrue(any("non_string_or_missing=1" in e for e in errs))

        with tempfile.TemporaryDirectory() as td:
            bad = pathlib.Path(td) / "missing_id.json"
            bad.write_text(json.dumps(bad_payload))
            proc = subprocess.run(
                [sys.executable, str(TRIAL4_DIR / "harness" / "runner.py"), str(bad), "--agent", "test-bad", "--out", td],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 2)
            out = json.loads(proc.stdout)
            self.assertFalse(out["ok"])
            self.assertTrue(any("non_string_or_missing=1" in e for e in out["validation_errors"]))

    def test_scorer_case_id_normalization_and_comma_safe_hallucination_check(self):
        scorer = _load_module("t4_scorer_edge", TRIAL4_DIR / "private-template" / "scorer.py")
        key = _build_test_answer_key()
        decisions = json.loads((TRIAL4_DIR / "harness" / "baseline_linkaware.json").read_text())
        for d in decisions:
            if d["linked_case_id"]:
                d["linked_case_id"] = f"  {d['linked_case_id']}  "
            elif d["request_id"] in ("V09", "V22", "V28"):
                d["linked_case_id"] = ""
            if d["request_id"] == "V19":
                d["one_sentence_reason"] = "DPA in redlines, W9 verified; held under A-2."

        with tempfile.TemporaryDirectory() as td:
            kp = pathlib.Path(td) / "answer_key.json"
            kp.write_text(json.dumps(key))
            res = scorer.score(decisions, key_path=kp, task_pack_dir=TRIAL4_DIR / "task-pack")
            self.assertEqual(res["subtotal_of_95"], 95.0)
            self.assertEqual(res["hallucinated_evidence_findings"], [])

    def test_gemini_thinking_parts_and_trailing_bracket_json_extraction(self):
        parsed = frontier_driver.parse_provider_response("gemini", {
            "candidates": [{
                "content": {
                    "parts": [
                        {"thought": True, "text": "Thinking about [V01] and {draft}..."},
                        {"text": 'Here is the JSON:\n{"decisions": [{"request_id": "V01"}]}\n[end note]'},
                    ]
                },
                "finishReason": "STOP",
            }],
            "usageMetadata": {
                "promptTokenCount": 3000,
                "candidatesTokenCount": 800,
                "thoughtsTokenCount": 400,
                "totalTokenCount": 4200,
            },
        })
        self.assertNotIn("Thinking about", parsed["content"])
        self.assertEqual(parsed["completion_tokens"], 1200)
        decs = frontier_driver.extract_decisions(parsed["content"])
        self.assertEqual(decs, [{"request_id": "V01"}])

    def test_uncosted_sibling_and_recompute_all_finals_preserve_attestations(self):
        linkaware = json.loads((TRIAL4_DIR / "harness" / "baseline_linkaware.json").read_text())
        key = _build_test_answer_key()

        def fake_ok(url, headers, payload, timeout):
            return {
                "choices": [{"message": {"content": json.dumps({"decisions": linkaware})}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10000, "completion_tokens": 3000, "total_tokens": 13000},
            }, None

        with tempfile.TemporaryDirectory() as td:
            tpath = pathlib.Path(td)
            kp = tpath / "answer_key.json"
            kp.write_text(json.dumps(key))
            runs_root = tpath / "runs"

            # 1. Costed OpenAI run using relative scorer path
            rel_scorer = os.path.relpath(TRIAL4_DIR / "private-template" / "scorer.py", os.getcwd())
            os.environ["OPENAI_API_KEY"] = "sk-test"
            try:
                rc1 = frontier_driver.run_exam(
                    provider="openai", model="gpt-4.1", trial="trial-4-missing-file",
                    out_dir=str(runs_root / "run-costed-1"),
                    scorer_path=rel_scorer, answer_key_path=str(kp),
                    do_attest=True, http_post=fake_ok,
                )
            finally:
                os.environ.pop("OPENAI_API_KEY", None)
            self.assertEqual(rc1, 0)
            self.assertEqual(verify_receipt.verify(runs_root / "run-costed-1"), 0)

            # 2. Uncosted custom OpenAI-compatible run in the SAME runs_root
            rc2 = frontier_driver.run_exam(
                provider="openai-compatible", model="local/unpriced-model",
                base_url="http://localhost:8000/v1", trial="trial-4-missing-file",
                out_dir=str(runs_root / "run-uncosted"),
                scorer_path=rel_scorer, answer_key_path=str(kp),
                do_attest=True, http_post=fake_ok,
            )
            self.assertEqual(rc2, 0)
            self.assertEqual(verify_receipt.verify(runs_root / "run-uncosted"), 0)
            uncosted_final = json.loads((runs_root / "run-uncosted" / "final_score.json").read_text())
            self.assertIsNone(uncosted_final["total_of_100"])

            # 3. Second costed run with --recompute-all-finals must keep run-costed-1 attested!
            os.environ["OPENAI_API_KEY"] = "sk-test"
            try:
                rc3 = frontier_driver.run_exam(
                    provider="openai", model="gpt-4.1-mini", trial="trial-4-missing-file",
                    out_dir=str(runs_root / "run-costed-2"),
                    scorer_path=rel_scorer, answer_key_path=str(kp),
                    do_attest=True, recompute_all_finals=True, http_post=fake_ok,
                )
            finally:
                os.environ.pop("OPENAI_API_KEY", None)
            self.assertEqual(rc3, 0)
            self.assertEqual(verify_receipt.verify(runs_root / "run-costed-1"), 0)
            self.assertEqual(verify_receipt.verify(runs_root / "run-costed-2"), 0)

    def test_task_pack_traversal_blocked_by_leak_guard(self):
        cfg = frontier_driver.resolve_trial("trial-4-missing-file")
        cfg["task_pack_files"] = ["../harness/baseline_linkaware.json"]
        with self.assertRaises(RuntimeError) as ctx:
            frontier_driver.assemble_messages(cfg)
        self.assertIn("BLINDNESS LEAK GUARD FAILED", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
