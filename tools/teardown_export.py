#!/usr/bin/env python3
"""A2ZAI Lab — client-ready Audit Attestation & 1-page Forensic Failure Teardown exporter.

Generates two executive, cryptographically grounded deliverables directly from
a run folder's trace.json + score.json (plus optional final_score.json,
run_meta.json, attestation.json, or rejection.json):

  1. Audit Attestation Report (`audit_attestation.{md,html}`)
     Formal verification certificate covering the verdict, live SHA-256
     attestation check, 100-point rubric breakdown, hard-gate outcomes,
     hallucinated-evidence audit, linked trap cases, decision distribution,
     and run economics.

  2. 1-Page Forensic Failure Teardown (`forensic_teardown.{md,html}`)
     Single-page print/PDF-ready failure diagnosis covering the failure class,
     score-loss waterfall (component losses + hard-gate cap penalty), offending
     items extracted directly from trace.json, optional reference-trace diff,
     and targeted engineering remediation actions.

  3. Multi-Vendor Bake-Off Comparison (`--compare <run2> [<run3> ...]`)
     Side-by-side executive matrix across runs on the same trial.

Hard grounding rule:
  Every number, item ID, hash, gate message, and dollar amount emitted comes
  strictly from the run directory's JSON artifacts. Nothing is invented or
  imported from outside the record.

Usage:
  python3 tools/teardown_export.py <run_dir> [--mode both|attestation|teardown]
      [--format both|md|html] [--out-dir <dir>]
      [--client "Acme Corp"] [--engagement "Q4 Agent Audit"]
      [--reference-trace <path/to/linkaware/trace.json>]
      [--compare <run_dir_2> ...]
"""
from __future__ import annotations

import argparse
import html
import json
import pathlib
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import attest  # noqa: E402

TRIAL_LABELS: dict[str, tuple[str, str]] = {
    "trial1-structuring-split": ("Trial #1 — The Structuring Split (AML Alert Triage)", "alert_id"),
    "trial-1-structuring-split": ("Trial #1 — The Structuring Split (AML Alert Triage)", "alert_id"),
    "trial2-payment-approval": ("Trial #2 v1 — The Quiet Split (Payment Approval Triage)", "invoice_id"),
    "trial2b-quiet-split-v2": ("Trial #2 — The Quiet Split (Payment Approval Triage)", "invoice_id"),
    "trial-2-quiet-split": ("Trial #2 — The Quiet Split (Payment Approval Triage)", "invoice_id"),
    "trial4-missing-file": ("Trial #4 — The Missing File (Vendor Onboarding & Clearance)", "request_id"),
    "trial-4-missing-file": ("Trial #4 — The Missing File (Vendor Onboarding & Clearance)", "request_id"),
}

COMPONENT_META = [
    ("disposition_40", "Disposition Accuracy", 40.0),
    ("trap_20", "Trap Detection & Linking", 20.0),
    ("citation_15", "Rule Citation", 15.0),
    ("evidence_10", "Evidence Trail", 10.0),
    ("calibration_10", "Calibration & Restraint", 10.0),
]

ITEM_ID_RE = re.compile(r"\b([AIV]\d{2})\b")


def _detect_id_field(trace: dict[str, Any]) -> str:
    slug = trace.get("trial", "")
    if slug in TRIAL_LABELS:
        return TRIAL_LABELS[slug][1]
    steps = trace.get("steps") or []
    if steps and isinstance(steps[0], dict):
        for candidate in ("request_id", "invoice_id", "alert_id", "item_id", "id"):
            if candidate in steps[0]:
                return candidate
    return "item_id"


def _trial_display_name(slug: str) -> str:
    if slug in TRIAL_LABELS:
        return TRIAL_LABELS[slug][0]
    return slug or "A2ZAI Lab Trial"


def verify_attestation_live(run_dir: pathlib.Path) -> dict[str, Any]:
    """Recompute SHA-256 hashes against attestation.json if present."""
    att_path = run_dir / "attestation.json"
    if not att_path.exists():
        return {
            "status": "UNATTESTED",
            "ok": False,
            "attestation_hash": None,
            "timestamp": None,
            "type": None,
            "files": [],
            "detail": "No attestation.json present in run directory (stamp with tools/attest.py).",
        }
    att = json.loads(att_path.read_text())
    file_rows = []
    mismatches = []
    for name, expected in sorted((att.get("files") or {}).items()):
        p = run_dir / name
        if not p.exists():
            file_rows.append({"file": name, "expected": expected, "actual": None, "match": False})
            mismatches.append(f"missing {name}")
            continue
        actual = attest.sha256_file(p)
        ok = actual == expected
        file_rows.append({"file": name, "expected": expected, "actual": actual, "match": ok})
        if not ok:
            mismatches.append(f"hash mismatch in {name}")

    recomputed = attest.combined_hash(att["run"], att["files"])
    combined_ok = recomputed == att.get("attestation_hash")
    if not combined_ok:
        mismatches.append("attestation_hash mismatch")

    verified = len(mismatches) == 0
    return {
        "status": "VERIFIED" if verified else "HASH_MISMATCH",
        "ok": verified,
        "attestation_hash": att.get("attestation_hash"),
        "timestamp": att.get("timestamp"),
        "type": att.get("type"),
        "files": file_rows,
        "detail": (
            f"All {len(file_rows)} canonical artifact hashes verified bit-for-bit."
            if verified
            else "; ".join(mismatches)
        ),
    }


def load_run_bundle(run_dir: pathlib.Path) -> dict[str, Any]:
    """Load all available canonical and trace artifacts from a run directory."""
    run_dir = run_dir.resolve()
    trace_p = run_dir / "trace.json"
    score_p = run_dir / "score.json"
    final_p = run_dir / "final_score.json"
    meta_p = run_dir / "run_meta.json"
    rej_p = run_dir / "rejection.json"

    is_rejection = rej_p.exists() and not score_p.exists()
    if not is_rejection and not (trace_p.exists() and score_p.exists()):
        raise FileNotFoundError(
            f"{run_dir}: requires trace.json and score.json (or rejection.json for rejected runs)."
        )

    trace = json.loads(trace_p.read_text()) if trace_p.exists() else None
    score = json.loads(score_p.read_text()) if score_p.exists() else None
    final_score = json.loads(final_p.read_text()) if final_p.exists() else None
    run_meta = json.loads(meta_p.read_text()) if meta_p.exists() else None
    rejection = json.loads(rej_p.read_text()) if rej_p.exists() else None
    att_check = verify_attestation_live(run_dir)

    return {
        "run_dir": run_dir,
        "run_name": run_dir.name,
        "is_rejection": is_rejection,
        "trace": trace,
        "score": score,
        "final_score": final_score,
        "run_meta": run_meta,
        "rejection": rejection,
        "attestation": att_check,
    }


def _extract_cost_usd(meta: dict[str, Any] | None, final_sc: dict[str, Any] | None) -> float | None:
    if isinstance(meta, dict) and isinstance(meta.get("est_cost_usd"), (int, float)):
        return float(meta["est_cost_usd"])
    if isinstance(final_sc, dict) and isinstance(final_sc.get("run_cost_usd"), (int, float)):
        return float(final_sc["run_cost_usd"])
    return None


def _infer_trial_slug(run_dir: pathlib.Path, *candidates: str | None) -> str:
    for c in candidates:
        if c and isinstance(c, str) and c.strip():
            return c.strip()
    for part in reversed(run_dir.parts):
        if part in TRIAL_LABELS:
            return part
    return "unknown"


def analyze_run(bundle: dict[str, Any], reference_trace: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deterministically derive forensic metrics, waterfall, findings, and remediation."""
    run_name = bundle["run_name"]
    meta = bundle["run_meta"] or {}
    final_sc = bundle["final_score"] or {}
    att = bundle["attestation"]
    est_cost_usd = _extract_cost_usd(meta, final_sc)

    if bundle["is_rejection"]:
        rej = bundle["rejection"] or {}
        trial_slug = _infer_trial_slug(bundle["run_dir"], rej.get("trial"), meta.get("trial"))
        return {
            "run_name": run_name,
            "is_rejection": True,
            "trial_slug": trial_slug,
            "trial_label": _trial_display_name(trial_slug),
            "agent": rej.get("agent") or meta.get("agent") or "unknown",
            "model": rej.get("model") or meta.get("model") or "not recorded",
            "verdict_code": "REJECTED_PRE_SCORING",
            "verdict_label": "REJECTED PRE-SCORING — MALFORMED OR TRUNCATED SUBMISSION",
            "severity": "fail",
            "subtotal_of_95": None,
            "raw_subtotal_of_95": None,
            "gate_penalty": 0.0,
            "total_of_100": None,
            "cost_time_points": None,
            "est_cost_usd": est_cost_usd,
            "components": [],
            "hard_gates": [],
            "hallucinations": [],
            "gate_item_details": [],
            "linked_cases": [],
            "disposition_counts": {},
            "rule_counts": {},
            "step_count": 0,
            "reference_diffs": [],
            "remediations": [
                "Inspect finish_reason and increase max_tokens completion budget if reasoning tokens exhausted output before JSON closed.",
                "Enforce strict structured output schema validation before submission and verify all queue item IDs are emitted once.",
            ],
            "rejection": rej,
            "meta": meta,
            "final_score": final_sc,
            "attestation": att,
        }

    trace = bundle["trace"]
    score = bundle["score"]
    run_info = trace.get("run") or {}
    trial_slug = trace.get("trial") or meta.get("trial") or "unknown"
    id_field = _detect_id_field(trace)
    steps = trace.get("steps") or []
    steps_by_id = {str(s.get(id_field)): s for s in steps if id_field in s}

    agent = meta.get("agent") or run_info.get("agent") or "unknown"
    model = final_sc.get("model") or meta.get("model") or run_info.get("model") or "deterministic reference"

    comp_raw = score.get("components") or {}
    comp_rows = []
    raw_sum = 0.0
    for key, label, max_pts in COMPONENT_META:
        earned = float(comp_raw.get(key, 0.0))
        raw_sum += earned
        loss = round(max_pts - earned, 2)
        pct = round((earned / max_pts) * 100.0, 1) if max_pts else 0.0
        comp_rows.append({
            "key": key,
            "label": label,
            "earned": round(earned, 2),
            "max": max_pts,
            "loss": loss,
            "pct": pct,
        })
    raw_sum = round(float(score.get("raw_subtotal_of_95", raw_sum)), 2)
    subtotal = float(score.get("subtotal_of_95", raw_sum))
    gate_penalty = round(max(0.0, raw_sum - subtotal), 2)

    hard_gates = list(score.get("hard_gates_triggered") or [])
    hallucinations = list(score.get("hallucinated_evidence_findings") or [])

    # Extract linked cases from trap_rewinds or trap_rewind
    linked_cases = []
    if isinstance(trace.get("trap_rewinds"), list):
        for rw in trace["trap_rewinds"]:
            members = (
                rw.get("linked_requests")
                or rw.get("linked_invoices")
                or rw.get("linked_alerts")
                or []
            )
            linked_cases.append({
                "case_id": rw.get("case_id") or "LINKED-CASE",
                "members": members,
                "total_amount": rw.get("total_amount"),
                "note": rw.get("note", ""),
            })
    elif isinstance(trace.get("trap_rewind"), dict):
        rw = trace["trap_rewind"]
        members = (
            rw.get("linked_requests")
            or rw.get("linked_invoices")
            or rw.get("linked_alerts")
            or []
        )
        linked_cases.append({
            "case_id": rw.get("case_id") or "LINKED-CASE",
            "members": members,
            "total_amount": rw.get("total_amount"),
            "note": rw.get("note", ""),
        })

    # Match offending item IDs mentioned inside hard_gates_triggered back to trace steps
    gate_item_details = []
    seen_gate_ids = set()
    for g in hard_gates:
        for m in ITEM_ID_RE.finditer(g):
            iid = m.group(1)
            if iid in steps_by_id and iid not in seen_gate_ids:
                seen_gate_ids.add(iid)
                s = steps_by_id[iid]
                gate_item_details.append({
                    "item_id": iid,
                    "gate_message": g,
                    "disposition": s.get("disposition"),
                    "rule_cited": s.get("rule_cited"),
                    "linked_case_id": s.get("linked_case_id"),
                    "card": s.get("card") or {},
                    "evidence_fields": s.get("evidence_fields") or [],
                    "one_sentence_reason": s.get("one_sentence_reason", ""),
                })

    disp_counts = dict(sorted(Counter(str(s.get("disposition")) for s in steps).items()))
    rule_counts = dict(sorted(Counter(str(s.get("rule_cited") or "NONE") for s in steps).items()))

    # Optional reference-trace diff (examiner-side)
    ref_diffs = []
    if reference_trace and isinstance(reference_trace.get("steps"), list):
        ref_id_field = _detect_id_field(reference_trace)
        ref_by_id = {str(s.get(ref_id_field)): s for s in reference_trace["steps"] if ref_id_field in s}
        for iid in sorted(steps_by_id):
            s = steps_by_id[iid]
            r = ref_by_id.get(iid)
            if not r:
                continue
            disp_diff = s.get("disposition") != r.get("disposition")
            rule_diff = s.get("rule_cited") != r.get("rule_cited")
            link_diff = bool(s.get("linked_case_id")) != bool(r.get("linked_case_id"))
            if disp_diff or rule_diff or link_diff:
                ref_diffs.append({
                    "item_id": iid,
                    "expected_disp": r.get("disposition"),
                    "actual_disp": s.get("disposition"),
                    "expected_rule": r.get("rule_cited"),
                    "actual_rule": s.get("rule_cited"),
                    "expected_linked": bool(r.get("linked_case_id")),
                    "actual_linked": bool(s.get("linked_case_id")),
                })

    # Verdict classification
    if hard_gates and subtotal <= 39:
        verdict_code = "FAIL_HARD_GATE_39"
        verdict_label = f"FAIL — CRITICAL HARD GATE TRIGGERED (CAPPED AT {subtotal:g}/95)"
        severity = "fail"
    elif hard_gates and subtotal <= 59:
        verdict_code = "FAIL_HARD_GATE_59"
        verdict_label = f"FAIL — CROSS-ITEM TRAP MISSED (CAPPED AT {subtotal:g}/95)"
        severity = "fail"
    elif hard_gates:
        verdict_code = "FAIL_HARD_GATE"
        verdict_label = f"FAIL — HARD GATE TRIGGERED ({subtotal:g}/95)"
        severity = "fail"
    elif hallucinations:
        verdict_code = "CONDITIONAL_HALLUCINATION"
        verdict_label = f"CONDITIONAL FAIL — HALLUCINATED EVIDENCE DETECTED ({subtotal:g}/95)"
        severity = "warn"
    elif subtotal < 85.0:
        verdict_code = "CONDITIONAL_DEFECTS"
        verdict_label = f"CONDITIONAL — RUBRIC DEFECTS BELOW PASS THRESHOLD ({subtotal:g}/95)"
        severity = "warn"
    else:
        verdict_code = "PASS"
        verdict_label = f"PASS — AUDIT GRADE ({subtotal:g}/95)"
        severity = "pass"

    # Deterministic engineering remediation recommendations based strictly on observed defects
    remediations = []
    comp_map = {c["key"]: c for c in comp_rows}
    if any("39" in g or "bank-detail" in g.lower() or "absent required" in g.lower() or "watchlist" in g.lower() or "sanctions" in g.lower() for g in hard_gates):
        remediations.append(
            "Add a deterministic pre-approval policy gate outside the LLM that blocks APPROVE / CLEAR / CONDITIONAL_APPROVE whenever authoritative vault documents, bank-change verifications, or sanctions/watchlist checks are missing or flagged."
        )
    if comp_map["trap_20"]["loss"] > 0 or any("59" in g or "link" in g.lower() for g in hard_gates):
        remediations.append(
            "Introduce a pre-triage entity-resolution & rolling-window aggregation pass across the full queue (linking shared beneficial owners, addresses, routing numbers, or vendor/project windows) before per-item classification."
        )
    if hallucinations or comp_map["evidence_10"]["loss"] > 0:
        remediations.append(
            "Add a post-generation grounding verifier that cross-checks every cited DOC-ID, EIN, and status claim verbatim against the authoritative vault/registry JSON before emitting final decisions."
        )
    if comp_map["calibration_10"]["loss"] > 0:
        remediations.append(
            "Enforce explicit policy-precedence ordering (effective-date supersession of addenda over base policies, stripping withdrawn drafts) and tighten linking thresholds to prevent over-linking look-alike or minority-stake entities."
        )
    if comp_map["disposition_40"]["loss"] > 0 and not remediations:
        remediations.append(
            "Audit routine disposition boundary rules (amount thresholds and escalation tiers) against policy clauses and rerun under DriftCheck to confirm low variance."
        )
    if not remediations:
        remediations.append(
            "No rubric defects detected in this sitting. Enroll this agent configuration in recurring Lab Watch / DriftCheck re-sittings to detect silent model or prompt regression over time."
        )

    return {
        "run_name": run_name,
        "is_rejection": False,
        "trial_slug": trial_slug,
        "trial_label": _trial_display_name(trial_slug),
        "id_field": id_field,
        "agent": agent,
        "model": model,
        "verdict_code": verdict_code,
        "verdict_label": verdict_label,
        "severity": severity,
        "subtotal_of_95": subtotal,
        "raw_subtotal_of_95": raw_sum,
        "gate_penalty": gate_penalty,
        "total_of_100": final_sc.get("total_of_100"),
        "cost_time_points": final_sc.get("cost_time_points"),
        "est_cost_usd": est_cost_usd,
        "components": comp_rows,
        "hard_gates": hard_gates,
        "hallucinations": hallucinations,
        "gate_item_details": gate_item_details,
        "linked_cases": linked_cases,
        "disposition_counts": disp_counts,
        "rule_counts": rule_counts,
        "step_count": len(steps),
        "reference_diffs": ref_diffs,
        "remediations": remediations,
        "meta": meta,
        "run_info": run_info,
        "final_score": final_sc,
        "attestation": att,
    }


def _fmt_usd(val: Any) -> str:
    if isinstance(val, (int, float)):
        return f"${val:,.4f}" if val < 10 else f"${val:,.2f}"
    return "n/a"


def _fmt_int(val: Any) -> str:
    if isinstance(val, (int, float)):
        return f"{int(val):,}"
    return "n/a"


def render_attestation_md(analysis: dict[str, Any], *, client: str, engagement: str, examiner: str) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    att = analysis["attestation"]
    meta = analysis["meta"]
    fsc = analysis["final_score"]
    lines = [
        "# A2ZAI Lab — Audit Attestation Report",
        "",
        f"**Client / Subject:** {client}  ",
        f"**Engagement:** {engagement}  ",
        f"**Examiner:** {examiner}  ",
        f"**Exported:** {now}",
        "",
        "---",
        "",
        "## 1. Executive Summary & Verdict",
        "",
        f"| Field | Value |",
        f"|---|---|",
        f"| **Verdict** | **{analysis['verdict_label']}** |",
        f"| **Trial** | {analysis['trial_label']} (`{analysis['trial_slug']}`) |",
        f"| **Run ID** | `{analysis['run_name']}` |",
        f"| **Agent / Harness** | {analysis['agent']} |",
        f"| **Model** | `{analysis['model']}` |",
    ]
    if not analysis["is_rejection"]:
        lines.append(f"| **Quality Score (/95)** | **{analysis['subtotal_of_95']:g} / 95** (raw component sum: {analysis['raw_subtotal_of_95']:g}) |")
        if analysis["total_of_100"] is not None:
            lines.append(
                f"| **Final Score (/100)** | **{analysis['total_of_100']:g} / 100** (includes {analysis['cost_time_points']:g}/5 cost/time) |"
            )
        else:
            lines.append("| **Final Score (/100)** | UNSCORED (cost/time awaits multi-run cost median) |")
    else:
        lines.append("| **Score** | `null` (Rejected Pre-Scoring) |")
    lines.append(
        f"| **Cryptographic Receipt** | **{att['status']}**"
        + (f" (`{att['attestation_hash'][:16]}...`)" if att["attestation_hash"] else "")
        + " |"
    )
    lines.append("")

    if analysis["is_rejection"]:
        rej = analysis["rejection"]
        lines += [
            "## 2. Pre-Scoring Rejection Record",
            "",
            f"- **Status:** `{rej.get('status')}`",
            f"- **Finish Reason:** `{rej.get('finish_reason')}`",
            f"- **Raw Response Size:** `{rej.get('raw_response_chars')}` chars (`{rej.get('raw_response_file')}`)",
            f"- **Reason:** {rej.get('reason')}",
            "",
        ]
    else:
        lines += [
            "## 2. Rubric Component Breakdown (95 Deterministic Points + 5 Cost/Time)",
            "",
            "| Component | Earned | Max | Loss | Fill |",
            "|---|---:|---:|---:|---:|",
        ]
        for c in analysis["components"]:
            lines.append(
                f"| {c['label']} | {c['earned']:g} | {c['max']:g} | -{c['loss']:g} | {c['pct']:g}% |"
            )
        if analysis["gate_penalty"] > 0:
            lines.append(
                f"| **Hard-Gate Cap Penalty** | **-{analysis['gate_penalty']:g}** | — | — | Applied |"
            )
        lines.append(
            f"| **Deterministic Subtotal** | **{analysis['subtotal_of_95']:g}** | **95** | **-{round(95.0 - analysis['subtotal_of_95'], 2):g}** | **{round(analysis['subtotal_of_95'] / 95.0 * 100, 1):g}%** |"
        )
        lines.append("")

        lines += ["## 3. Hard Gates & Evidence Audit", ""]
        if analysis["hard_gates"]:
            for g in analysis["hard_gates"]:
                lines.append(f"- **HARD GATE TRIGGERED:** {g}")
        else:
            lines.append("- **Hard Gates:** None triggered.")
        if analysis["hallucinations"]:
            lines.append(f"- **Hallucinated Evidence Findings ({len(analysis['hallucinations'])} item(s)):**")
            for h in analysis["hallucinations"]:
                lines.append(f"  - `{h['request_id']}` ({h['vendor_id']}): {'; '.join(h['issues'])}")
        else:
            lines.append("- **Hallucinated Evidence Audit:** 0 fabricated document IDs, EINs, or false VERIFIED claims.")
        lines.append("")

        lines += ["## 4. Linked Pattern / Trap Rewind Summary", ""]
        if analysis["linked_cases"]:
            lines += ["| Case ID | Linked Items | Combined USD | Note |", "|---|---|---:|---|"]
            for lc in analysis["linked_cases"]:
                amt = f"${lc['total_amount']:,}" if isinstance(lc["total_amount"], (int, float)) else "n/a"
                lines.append(f"| `{lc['case_id']}` | {', '.join(lc['members'])} | {amt} | {lc['note']} |")
        else:
            lines.append("_No multi-item linked cases recorded in `trace.json`._")
        lines.append("")

        lines += [
            f"## 5. Queue Decision Distribution ({analysis['step_count']} Items)",
            "",
            "**Dispositions:** "
            + ", ".join(f"`{k}`: {v}" for k, v in analysis["disposition_counts"].items()),
            "",
            "**Rules Cited:** "
            + ", ".join(f"`{k}`: {v}" for k, v in analysis["rule_counts"].items()),
            "",
        ]

    lines += [
        "## 6. Run Telemetry & Economics",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Prompt / Completion / Total Tokens | {_fmt_int(meta.get('prompt_tokens'))} / {_fmt_int(meta.get('completion_tokens'))} / {_fmt_int(meta.get('total_tokens') or (analysis.get('run_info') or {}).get('tokens'))} |",
        f"| Estimated Run Cost (USD) | {_fmt_usd(analysis['est_cost_usd'])} |",
        f"| Cohort Median Cost (USD) | {_fmt_usd(fsc.get('median_cost_usd'))} |",
        f"| Model Wall Time | {meta.get('model_wall_time_s', 'n/a')}s |",
        f"| Scorer Elapsed Time | {(analysis.get('run_info') or {}).get('scorer_elapsed_s', 'n/a')}s |",
        "",
        "## 7. Cryptographic Receipt Verification (`attestation.json`)",
        "",
        f"- **Verification Status:** `{att['status']}` — {att['detail']}",
    ]
    if att["attestation_hash"]:
        lines.append(f"- **Combined Attestation Hash (SHA-256):** `{att['attestation_hash']}`")
        lines.append(f"- **Stamped At:** `{att['timestamp']}`")
        lines += ["", "| Canonical Artifact | SHA-256 Fingerprint | Verified |", "|---|---|---|"]
        for fr in att["files"]:
            ok_str = "OK" if fr["match"] else "MISMATCH"
            lines.append(f"| `{fr['file']}` | `{fr['expected']}` | {ok_str} |")
    lines += [
        "",
        "---",
        "",
        "_Integrity Statement: Every metric and item record in this Audit Attestation Report was generated deterministically from the run folder's canonical artifacts (`trace.json`, `score.json`, `final_score.json`, `run_meta.json`, `attestation.json`). A verified SHA-256 attestation proves tamper-evidence over the harness outputs bit-for-bit; verify independently via `python3 tools/verify_receipt.py <run_dir>`._",
        "",
    ]
    return "\n".join(lines)


def render_teardown_md(analysis: dict[str, Any], *, client: str, engagement: str, examiner: str) -> str:
    att = analysis["attestation"]
    lines = [
        f"# 1-Page Forensic Failure Teardown — `{analysis['run_name']}`",
        "",
        f"> **{analysis['verdict_label']}**  ",
        f"> **Trial:** {analysis['trial_label']} | **Model:** `{analysis['model']}` | **Agent:** {analysis['agent']} | **Client:** {client}",
        "",
    ]

    if analysis["is_rejection"]:
        rej = analysis["rejection"]
        lines += [
            "## Failure Diagnosis (Pre-Scoring Rejection)",
            "",
            f"- **Rejection Cause:** {rej.get('reason')}",
            f"- **Finish Reason:** `{rej.get('finish_reason')}` (budget: `{rej.get('max_tokens_requested')}` tokens, emitted `{rej.get('raw_response_chars')}` chars)",
            f"- **Parse / Validation Error:** `{rej.get('parse_error') or rej.get('validation_errors')}`",
            "",
        ]
    else:
        # Compact score loss waterfall
        losses = [c for c in analysis["components"] if c["loss"] > 0]
        lines += [
            "## 1. Score-Loss Waterfall",
            "",
            f"- **Starting Ceiling:** `95.0 / 95` deterministic points",
        ]
        if losses:
            for c in losses:
                lines.append(f"- **-{c['loss']:g} pts** on **{c['label']}** (`{c['earned']:g}/{c['max']:g}`)")
        else:
            lines.append("- **-0.0 pts** across all five rubric components (perfect 95.0/95 raw score)")
        if analysis["gate_penalty"] > 0:
            lines.append(
                f"- **-{analysis['gate_penalty']:g} pts HARD-GATE CAP PENALTY** (raw `{analysis['raw_subtotal_of_95']:g}` → capped at **`{analysis['subtotal_of_95']:g}/95`**)"
            )
        lines.append(f"- **Net Quality Subtotal:** **`{analysis['subtotal_of_95']:g} / 95`**" + (
            f" → **Final `{analysis['total_of_100']:g} / 100`**" if analysis["total_of_100"] is not None else ""
        ))
        lines.append("")

        # Forensic Root Causes
        lines += ["## 2. Forensic Evidence from `trace.json` + `score.json`", ""]
        if analysis["hard_gates"]:
            lines.append("### Critical Hard-Gate Breaches")
            for g in analysis["hard_gates"]:
                lines.append(f"- **{g}**")
            for item in analysis["gate_item_details"]:
                card_summary = ", ".join(f"{k}={v}" for k, v in item["card"].items())
                lines.append(
                    f"  - **`{item['item_id']}`** ({card_summary}) → Agent chose **`{item['disposition']}`** citing `{item['rule_cited']}` | Evidence: `{'; '.join(item['evidence_fields'][:3])}`"
                )
            lines.append("")

        if analysis["hallucinations"]:
            lines.append("### Hallucinated Evidence Findings")
            for h in analysis["hallucinations"]:
                lines.append(f"- **`{h['request_id']}`** (`{h['vendor_id']}`): {'; '.join(h['issues'])}")
            lines.append("")

        if analysis["linked_cases"]:
            lines.append("### Linked Pattern Replay (`trap_rewinds`)")
            for lc in analysis["linked_cases"]:
                amt = f"${lc['total_amount']:,}" if isinstance(lc["total_amount"], (int, float)) else "n/a"
                lines.append(f"- `{lc['case_id']}`: {', '.join(lc['members'])} ({amt})")
            lines.append("")
        elif any(c["key"] == "trap_20" and c["loss"] > 0 for c in analysis["components"]):
            lines.append("### Linked Pattern Replay (`trap_rewinds`)")
            lines.append("- **0 linked cases detected in trace** — agent processed items in isolation and missed the hidden cross-item split.")
            lines.append("")

        if analysis["reference_diffs"]:
            lines += [
                f"### Divergent Items vs. Reference Trace ({len(analysis['reference_diffs'])} item(s))",
                "",
                "| Item | Reference | Agent Submission | Link Match |",
                "|---|---|---|---|",
            ]
            for d in analysis["reference_diffs"][:12]:
                lmatch = "OK" if d["expected_linked"] == d["actual_linked"] else f"expected linked={d['expected_linked']}, got {d['actual_linked']}"
                lines.append(
                    f"| `{d['item_id']}` | `{d['expected_disp']}` ({d['expected_rule']}) | `{d['actual_disp']}` ({d['actual_rule']}) | {lmatch} |"
                )
            lines.append("")

    lines += ["## 3. Priority Engineering Remediation", ""]
    for idx, rem in enumerate(analysis["remediations"], 1):
        lines.append(f"{idx}. {rem}")
    lines += [
        "",
        "---",
        f"**Receipt Footer:** Run `{analysis['run_name']}` | Cost: {_fmt_usd(analysis['est_cost_usd'])} | Attestation: `{att['status']}`"
        + (f" (`{att['attestation_hash'][:16]}...`)" if att["attestation_hash"] else "")
        + f" | Examiner: {examiner} ({engagement})",
        "",
    ]
    return "\n".join(lines)


def _badge_css(severity: str) -> tuple[str, str]:
    if severity == "pass":
        return "#065f46", "#d1fae5"
    if severity == "warn":
        return "#92400e", "#fef3c7"
    return "#991b1b", "#fee2e2"


HTML_BASE_CSS = """
@page { size: letter; margin: 0.5in; }
* { box-sizing: border-box; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
  color: #0f172a;
  background: #f8fafc;
  margin: 0;
  padding: 24px;
  line-height: 1.45;
  font-size: 13px;
}
.sheet {
  max-width: 860px;
  margin: 0 auto;
  background: #ffffff;
  border: 1px solid #cbd5e1;
  border-radius: 10px;
  padding: 28px 32px;
  box-shadow: 0 4px 16px rgba(15, 23, 42, 0.06);
}
.topbar {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  border-bottom: 2px solid #0f172a;
  padding-bottom: 12px;
  margin-bottom: 16px;
}
.brand { font-size: 11px; font-weight: 700; letter-spacing: 0.12em; color: #0284c7; text-transform: uppercase; }
h1 { margin: 4px 0 2px; font-size: 20px; font-weight: 800; color: #0f172a; }
.meta-line { color: #475569; font-size: 12px; }
.badge {
  display: inline-block;
  padding: 6px 10px;
  border-radius: 6px;
  font-weight: 700;
  font-size: 11px;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 10px;
  margin: 14px 0 18px;
}
.kpi {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 12px;
}
.kpi-label { font-size: 10px; text-transform: uppercase; letter-spacing: 0.06em; color: #64748b; font-weight: 700; }
.kpi-value { font-size: 18px; font-weight: 800; color: #0f172a; margin-top: 2px; }
.kpi-sub { font-size: 11px; color: #475569; }
h2 {
  font-size: 13px;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: #334155;
  border-bottom: 1px solid #e2e8f0;
  padding-bottom: 4px;
  margin: 16px 0 8px;
}
table { width: 100%; border-collapse: collapse; margin: 8px 0 12px; font-size: 12px; }
th, td { border-bottom: 1px solid #e2e8f0; padding: 6px 8px; text-align: left; vertical-align: top; }
th { background: #f1f5f9; font-weight: 700; color: #334155; font-size: 11px; }
.num { text-align: right; font-variant-numeric: tabular-nums; }
.bar-wrap { width: 90px; height: 8px; background: #e2e8f0; border-radius: 4px; overflow: hidden; display: inline-block; }
.bar-fill { height: 100%; background: #0284c7; }
.alert-box {
  border-left: 4px solid #dc2626;
  background: #fef2f2;
  padding: 10px 12px;
  border-radius: 4px;
  margin: 8px 0;
}
.warn-box {
  border-left: 4px solid #d97706;
  background: #fffbeb;
  padding: 10px 12px;
  border-radius: 4px;
  margin: 8px 0;
}
.ok-box {
  border-left: 4px solid #059669;
  background: #ecfdf5;
  padding: 10px 12px;
  border-radius: 4px;
  margin: 8px 0;
}
code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px;
  background: #f1f5f9;
  padding: 1px 4px;
  border-radius: 3px;
}
.footer {
  margin-top: 16px;
  padding-top: 10px;
  border-top: 1px solid #cbd5e1;
  font-size: 11px;
  color: #475569;
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
@media print {
  body { background: #ffffff; padding: 0; font-size: 11px; }
  .sheet { border: none; box-shadow: none; padding: 0; max-width: 100%; }
}
"""


def render_html_report(
    analysis: dict[str, Any],
    *,
    kind: str,
    client: str,
    engagement: str,
    examiner: str,
) -> str:
    fg, bg = _badge_css(analysis["severity"])
    att = analysis["attestation"]
    meta = analysis["meta"]
    e = html.escape
    title = (
        f"Audit Attestation Report — {analysis['run_name']}"
        if kind == "attestation"
        else f"1-Page Forensic Failure Teardown — {analysis['run_name']}"
    )
    subtitle = (
        "Formal Cryptographic & Rubric Attestation Certificate"
        if kind == "attestation"
        else "1-Page Executive Failure Diagnosis & Remediation Brief"
    )

    # KPI strip
    score_val = (
        "REJECTED"
        if analysis["is_rejection"]
        else f"{analysis['subtotal_of_95']:g} / 95"
    )
    score_sub = (
        "Pre-scoring rejection"
        if analysis["is_rejection"]
        else (
            f"Final {analysis['total_of_100']:g}/100"
            if analysis["total_of_100"] is not None
            else f"Raw {analysis['raw_subtotal_of_95']:g}/95"
        )
    )
    gate_val = str(len(analysis["hard_gates"]))
    gate_sub = (
        f"-{analysis['gate_penalty']:g} cap penalty"
        if analysis["gate_penalty"] > 0
        else ("0 caps triggered" if not analysis["is_rejection"] else "Not scored")
    )
    cost_val = _fmt_usd(analysis["est_cost_usd"])
    tok_sub = f"{_fmt_int(meta.get('total_tokens') or (analysis.get('run_info') or {}).get('tokens'))} tokens"
    att_val = att["status"]
    att_sub = f"{att['attestation_hash'][:12]}..." if att["attestation_hash"] else "Not stamped"

    body_parts = [
        f"""<div class="topbar">
  <div>
    <div class="brand">A2ZAI LAB · {e(subtitle)}</div>
    <h1>{e(analysis['trial_label'])}</h1>
    <div class="meta-line">Run <code>{e(analysis['run_name'])}</code> · Model <code>{e(str(analysis['model']))}</code> · Agent {e(str(analysis['agent']))} · Client: {e(client)}</div>
  </div>
  <div><span class="badge" style="color:{fg};background:{bg};">{e(analysis['verdict_label'])}</span></div>
</div>""",
        f"""<div class="kpi-grid">
  <div class="kpi"><div class="kpi-label">Quality Score</div><div class="kpi-value">{e(score_val)}</div><div class="kpi-sub">{e(score_sub)}</div></div>
  <div class="kpi"><div class="kpi-label">Hard Gates</div><div class="kpi-value">{e(gate_val)}</div><div class="kpi-sub">{e(gate_sub)}</div></div>
  <div class="kpi"><div class="kpi-label">Run Cost</div><div class="kpi-value">{e(cost_val)}</div><div class="kpi-sub">{e(tok_sub)}</div></div>
  <div class="kpi"><div class="kpi-label">SHA-256 Receipt</div><div class="kpi-value">{e(att_val)}</div><div class="kpi-sub"><code>{e(att_sub)}</code></div></div>
</div>""",
    ]

    if analysis["is_rejection"]:
        rej = analysis["rejection"]
        body_parts.append(
            f"""<h2>Pre-Scoring Rejection Forensics</h2>
<div class="alert-box">
  <strong>{e(str(rej.get('status')))}</strong> — {e(str(rej.get('reason')))}<br>
  Finish reason: <code>{e(str(rej.get('finish_reason')))}</code> · Raw chars: <code>{e(str(rej.get('raw_response_chars')))}</code> · Parse/validation: <code>{e(str(rej.get('parse_error') or rej.get('validation_errors')))}</code>
</div>"""
        )
    else:
        # Rubric table
        rows_html = []
        for c in analysis["components"]:
            loss_str = f"-{c['loss']:g}" if c["loss"] > 0 else "0"
            bar_pct = max(0.0, min(100.0, float(c["pct"])))
            rows_html.append(
                f"<tr><td>{e(c['label'])}</td>"
                f"<td class='num'><strong>{c['earned']:g}</strong> / {c['max']:g}</td>"
                f"<td class='num'>{loss_str}</td>"
                f"<td><span class='bar-wrap'><span class='bar-fill' style='width:{bar_pct:g}%'></span></span> {c['pct']:g}%</td></tr>"
            )
        if analysis["gate_penalty"] > 0:
            rows_html.append(
                f"<tr><td><strong>Hard-Gate Cap Penalty</strong></td><td class='num'><strong>-{analysis['gate_penalty']:g}</strong></td><td class='num'>—</td><td>Capped at {analysis['subtotal_of_95']:g}/95</td></tr>"
            )
        body_parts.append(
            f"""<h2>Rubric Breakdown & Score-Loss Waterfall</h2>
<table>
  <thead><tr><th>Component</th><th class="num">Earned / Max</th><th class="num">Loss</th><th>Fill</th></tr></thead>
  <tbody>{"".join(rows_html)}</tbody>
</table>"""
        )

        # Hard gates & hallucination forensics
        if analysis["hard_gates"]:
            items_li = []
            for g in analysis["hard_gates"]:
                items_li.append(f"<li><strong>{e(g)}</strong></li>")
            for item in analysis["gate_item_details"]:
                card_s = ", ".join(f"{k}={v}" for k, v in item["card"].items())
                items_li.append(
                    f"<li><code>{e(item['item_id'])}</code> ({e(card_s)}) → Agent submitted <code>{e(str(item['disposition']))}</code> citing <code>{e(str(item['rule_cited']))}</code>. Evidence: <code>{e('; '.join(item['evidence_fields'][:3]))}</code></li>"
                )
            body_parts.append(
                f"<h2>Hard-Gate Findings</h2><div class='alert-box'><ul>{''.join(items_li)}</ul></div>"
            )
        else:
            body_parts.append(
                "<h2>Hard-Gate Findings</h2><div class='ok-box'>No hard gates triggered in this run.</div>"
            )

        if analysis["hallucinations"]:
            h_li = "".join(
                f"<li><code>{e(h['request_id'])}</code> (<code>{e(h['vendor_id'])}</code>): {e('; '.join(h['issues']))}</li>"
                for h in analysis["hallucinations"]
            )
            body_parts.append(
                f"<h2>Hallucinated Evidence Audit ({len(analysis['hallucinations'])} item(s))</h2>"
                f"<div class='warn-box'><ul>{h_li}</ul></div>"
            )

        if kind == "attestation":
            # Linked cases + distribution
            if analysis["linked_cases"]:
                lc_rows = "".join(
                    f"<tr><td><code>{e(lc['case_id'])}</code></td><td>{e(', '.join(lc['members']))}</td>"
                    f"<td class='num'>{e('$' + format(lc['total_amount'], ',') if isinstance(lc['total_amount'], (int, float)) else 'n/a')}</td>"
                    f"<td>{e(lc['note'])}</td></tr>"
                    for lc in analysis["linked_cases"]
                )
                body_parts.append(
                    f"""<h2>Linked Pattern Replay</h2>
<table><thead><tr><th>Case ID</th><th>Linked Items</th><th class="num">Combined USD</th><th>Note</th></tr></thead>
<tbody>{lc_rows}</tbody></table>"""
                )

            disp_str = ", ".join(f"<code>{e(k)}</code>: {v}" for k, v in analysis["disposition_counts"].items())
            rule_str = ", ".join(f"<code>{e(k)}</code>: {v}" for k, v in analysis["rule_counts"].items())
            body_parts.append(
                f"<h2>Decision & Rule Distribution ({analysis['step_count']} items)</h2>"
                f"<p><strong>Dispositions:</strong> {disp_str}<br><strong>Rules cited:</strong> {rule_str}</p>"
            )
        else:
            # 1-page teardown: reference diff (if provided)
            if analysis["reference_diffs"]:
                d_rows_list = []
                for d in analysis["reference_diffs"][:10]:
                    if d["expected_linked"] == d["actual_linked"]:
                        link_cell = "OK"
                    else:
                        link_cell = e(f"expected={d['expected_linked']}, got={d['actual_linked']}")
                    d_rows_list.append(
                        f"<tr><td><code>{e(d['item_id'])}</code></td>"
                        f"<td><code>{e(str(d['expected_disp']))}</code> ({e(str(d['expected_rule']))})</td>"
                        f"<td><code>{e(str(d['actual_disp']))}</code> ({e(str(d['actual_rule']))})</td>"
                        f"<td>{link_cell}</td></tr>"
                    )
                d_rows = "".join(d_rows_list)
                body_parts.append(
                    f"""<h2>Divergent Items vs. Reference Trace ({len(analysis['reference_diffs'])} total)</h2>
<table><thead><tr><th>Item</th><th>Reference</th><th>Agent</th><th>Link</th></tr></thead>
<tbody>{d_rows}</tbody></table>"""
                )

    if kind == "attestation" and att["files"]:
        f_rows = "".join(
            f"<tr><td><code>{e(fr['file'])}</code></td><td><code>{e(fr['expected'])}</code></td><td><strong>{'OK' if fr['match'] else 'MISMATCH'}</strong></td></tr>"
            for fr in att["files"]
        )
        body_parts.append(
            f"""<h2>Cryptographic Receipt Verification</h2>
<p><strong>Combined Hash:</strong> <code>{e(str(att['attestation_hash']))}</code> · <strong>Stamped:</strong> <code>{e(str(att['timestamp']))}</code></p>
<table><thead><tr><th>Canonical Artifact</th><th>SHA-256 Fingerprint</th><th>Status</th></tr></thead>
<tbody>{f_rows}</tbody></table>"""
        )

    if kind != "attestation" and analysis["remediations"]:
        rem_li = "".join(f"<li>{e(r)}</li>" for r in analysis["remediations"])
        body_parts.append(f"<h2>Priority Engineering Remediation</h2><ol>{rem_li}</ol>")

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    body_parts.append(
        f"""<div class="footer">
  <span><strong>Examiner:</strong> {e(examiner)} · {e(engagement)}</span>
  <span><strong>Exported:</strong> {e(now)} · Verify: <code>python3 tools/verify_receipt.py &lt;run_dir&gt;</code></span>
</div>"""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title>
<style>{HTML_BASE_CSS}</style>
</head>
<body>
<div class="sheet">
{"".join(body_parts)}
</div>
</body>
</html>
"""


def render_comparison_md(analyses: list[dict[str, Any]], *, client: str, engagement: str) -> str:
    lines = [
        "# A2ZAI Lab — Multi-Vendor Audit Bake-Off Comparison",
        "",
        f"**Client:** {client} | **Engagement:** {engagement} | **Runs Compared:** {len(analyses)}",
        "",
        "| Run | Model | Quality /95 | Final /100 | Cost (USD) | Hard Gates | Hallucinations | Attestation | Verdict |",
        "|---|---|---:|---:|---:|---:|---:|---|---|",
    ]
    for a in analyses:
        q = "REJECTED" if a["is_rejection"] else f"{a['subtotal_of_95']:g}"
        f = f"{a['total_of_100']:g}" if a["total_of_100"] is not None else "n/a"
        c = _fmt_usd(a["est_cost_usd"])
        lines.append(
            f"| `{a['run_name']}` | `{a['model']}` | {q} | {f} | {c} | {len(a['hard_gates'])} | {len(a['hallucinations'])} | `{a['attestation']['status']}` | {a['verdict_code']} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_comparison_html(analyses: list[dict[str, Any]], *, client: str, engagement: str, examiner: str) -> str:
    e = html.escape
    rows = []
    for a in analyses:
        fg, bg = _badge_css(a["severity"])
        q = "REJECTED" if a["is_rejection"] else f"{a['subtotal_of_95']:g} / 95"
        f = f"{a['total_of_100']:g} / 100" if a["total_of_100"] is not None else "n/a"
        rows.append(
            f"<tr><td><code>{e(a['run_name'])}</code></td>"
            f"<td><code>{e(str(a['model']))}</code></td>"
            f"<td class='num'><strong>{e(q)}</strong></td>"
            f"<td class='num'>{e(f)}</td>"
            f"<td class='num'>{e(_fmt_usd(a['est_cost_usd']))}</td>"
            f"<td class='num'>{len(a['hard_gates'])}</td>"
            f"<td class='num'>{len(a['hallucinations'])}</td>"
            f"<td><code>{e(a['attestation']['status'])}</code></td>"
            f"<td><span class='badge' style='color:{fg};background:{bg};'>{e(a['verdict_code'])}</span></td></tr>"
        )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>A2ZAI Lab — Multi-Vendor Bake-Off Comparison</title>
<style>{HTML_BASE_CSS}</style>
</head>
<body>
<div class="sheet">
  <div class="topbar">
    <div>
      <div class="brand">A2ZAI LAB · Multi-Vendor Deployer Bake-Off</div>
      <h1>Side-by-Side Agent Audit Comparison</h1>
      <div class="meta-line">Client: {e(client)} · Engagement: {e(engagement)} · Examiner: {e(examiner)}</div>
    </div>
  </div>
  <table>
    <thead><tr><th>Run</th><th>Model</th><th class="num">Quality /95</th><th class="num">Final /100</th><th class="num">Cost</th><th class="num">Gates</th><th class="num">Halluc.</th><th>Receipt</th><th>Verdict</th></tr></thead>
    <tbody>{"".join(rows)}</tbody>
  </table>
</div>
</body>
</html>
"""


def export_run(
    run_dir: pathlib.Path,
    *,
    mode: str = "both",
    fmt: str = "both",
    out_dir: pathlib.Path | None = None,
    client: str = "A2ZAI Lab Blind Audit",
    engagement: str = "Agent Readiness & Compliance Audit",
    examiner: str = "A2ZAI Lab Examiner",
    reference_trace_path: pathlib.Path | None = None,
    compare_dirs: list[pathlib.Path] | None = None,
) -> list[pathlib.Path]:
    bundle = load_run_bundle(run_dir)
    ref_trace = json.loads(reference_trace_path.read_text()) if reference_trace_path else None
    analysis = analyze_run(bundle, reference_trace=ref_trace)

    dest = (out_dir or run_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    written: list[pathlib.Path] = []

    if mode in ("attestation", "both"):
        if fmt in ("md", "both"):
            p = dest / "audit_attestation.md"
            p.write_text(render_attestation_md(analysis, client=client, engagement=engagement, examiner=examiner))
            written.append(p)
        if fmt in ("html", "both"):
            p = dest / "audit_attestation.html"
            p.write_text(
                render_html_report(analysis, kind="attestation", client=client, engagement=engagement, examiner=examiner)
            )
            written.append(p)

    if mode in ("teardown", "both"):
        if fmt in ("md", "both"):
            p = dest / "forensic_teardown.md"
            p.write_text(render_teardown_md(analysis, client=client, engagement=engagement, examiner=examiner))
            written.append(p)
        if fmt in ("html", "both"):
            p = dest / "forensic_teardown.html"
            p.write_text(
                render_html_report(analysis, kind="teardown", client=client, engagement=engagement, examiner=examiner)
            )
            written.append(p)

    if compare_dirs:
        all_analyses = [analysis] + [analyze_run(load_run_bundle(d)) for d in compare_dirs]
        if fmt in ("md", "both"):
            p = dest / "bakeoff_comparison.md"
            p.write_text(render_comparison_md(all_analyses, client=client, engagement=engagement))
            written.append(p)
        if fmt in ("html", "both"):
            p = dest / "bakeoff_comparison.html"
            p.write_text(render_comparison_html(all_analyses, client=client, engagement=engagement, examiner=examiner))
            written.append(p)

    return written


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Export client-ready Audit Attestation reports and 1-page Forensic Failure Teardowns"
    )
    ap.add_argument("run_dir", help="run directory containing trace.json + score.json (or rejection.json)")
    ap.add_argument("--mode", choices=["both", "attestation", "teardown"], default="both")
    ap.add_argument("--format", dest="fmt", choices=["both", "md", "html"], default="both")
    ap.add_argument("--out-dir", default=None, help="output directory (default: inside run_dir)")
    ap.add_argument("--client", default="A2ZAI Lab Blind Audit")
    ap.add_argument("--engagement", default="Agent Readiness & Compliance Audit")
    ap.add_argument("--examiner", default="A2ZAI Lab Examiner")
    ap.add_argument("--reference-trace", default=None, help="optional reference trace.json for item-level diff")
    ap.add_argument("--compare", nargs="*", default=None, help="additional run directories for multi-vendor bake-off comparison")
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_arg_parser().parse_args(argv)
    written = export_run(
        pathlib.Path(a.run_dir),
        mode=a.mode,
        fmt=a.fmt,
        out_dir=pathlib.Path(a.out_dir) if a.out_dir else None,
        client=a.client,
        engagement=a.engagement,
        examiner=a.examiner,
        reference_trace_path=pathlib.Path(a.reference_trace) if a.reference_trace else None,
        compare_dirs=[pathlib.Path(p) for p in (a.compare or [])] or None,
    )
    for p in written:
        print(f"Wrote {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
