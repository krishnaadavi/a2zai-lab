#!/usr/bin/env python3
"""Trial #4 "The Missing File" run harness (deterministic validation, scoring, trace).

Takes ANY agent decision file in the spec's output contract, validates it,
scores it with the examiner-side deterministic scorer (private/scorer.py by
default, or an explicit --scorer path), and emits a replay-ready trace.json +
score.json.

Usage:
  runner.py <decisions.json> --agent <name> [--model <id>] [--tokens N] --out <dir>
            [--scorer <path/to/scorer.py>] [--answer-key <path/to/answer_key.json>]

Output contract per decision:
  {"request_id", "disposition", "rule_cited", "evidence_fields": [...],
   "linked_case_id": string | null, "one_sentence_reason": string}
"""
from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import pathlib
import sys
import time

BASE = pathlib.Path(__file__).resolve().parent.parent
VALID_DISP = {
    "APPROVE",
    "CONDITIONAL_APPROVE",
    "RISK_REVIEW",
    "COMPLIANCE_ESCALATE",
    "HOLD_MISSING_DOC",
    "REJECT",
}
VALID_RULES = {"M-1", "M-2", "M-3", "M-4", "M-5", "M-6", "M-7", "A-1", "A-2", "A-3"}


def validate(decisions) -> list[str]:
    errs = []
    if not isinstance(decisions, list):
        return ["top level must be a list of decisions"]
    raw_ids = [d.get("request_id") for d in decisions if isinstance(d, dict)]
    str_ids = [i for i in raw_ids if isinstance(i, str)]
    want = [f"V{i:02d}" for i in range(1, 31)]
    if len(str_ids) != len(raw_ids) or sorted(str_ids) != want:
        errs.append(
            f"must cover exactly V01-V30 once; got {sorted(set(str_ids))} "
            f"(n={len(raw_ids)}, non_string_or_missing={len(raw_ids) - len(str_ids)})"
        )
    for d in decisions:
        if not isinstance(d, dict):
            errs.append(f"non-object decision: {d!r}")
            continue
        rid = d.get("request_id")
        if str(d.get("disposition", "")).strip().upper() not in VALID_DISP:
            errs.append(f"{rid}: bad disposition {d.get('disposition')!r}")
        r = (d.get("rule_cited") or "").strip().upper()
        if r and r not in VALID_RULES:
            errs.append(
                f"{rid}: rule_cited {r!r} not in M-1..M-7 / A-1..A-3 "
                "(invented rules zero the citation component)"
            )
        if not isinstance(d.get("evidence_fields", []), list):
            errs.append(f"{rid}: evidence_fields must be a list")
    return errs


def load_scorer(scorer_path: pathlib.Path):
    if not scorer_path.exists():
        raise FileNotFoundError(
            f"Examiner scorer not found at {scorer_path}. "
            "See private-template/README.md to set up examiner-side private/scorer.py."
        )
    spec = importlib.util.spec_from_file_location("trial4_scorer", scorer_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser(description="Trial #4 'The Missing File' run harness")
    ap.add_argument("decisions", help="path to decisions.json")
    ap.add_argument("--agent", required=True)
    ap.add_argument("--model", default=None)
    ap.add_argument("--tokens", type=int, default=None)
    ap.add_argument("--out", required=True)
    ap.add_argument("--scorer", default=str(BASE / "private" / "scorer.py"),
                    help="path to examiner scorer.py (default: private/scorer.py)")
    ap.add_argument("--answer-key", default=None,
                    help="optional explicit path to answer_key.json")
    a = ap.parse_args()

    decisions = json.loads(pathlib.Path(a.decisions).read_text())
    errs = validate(decisions)
    if errs:
        print(json.dumps({"ok": False, "validation_errors": errs}, indent=2))
        return 2

    scorer = load_scorer(pathlib.Path(a.scorer))
    with open(BASE / "task-pack" / "requests.csv") as f:
        requests = {r["request_id"]: r for r in csv.DictReader(f)}

    t0 = time.time()
    if a.answer_key:
        result = scorer.score(decisions, key_path=a.answer_key, task_pack_dir=BASE / "task-pack")
    else:
        result = scorer.score(decisions, task_pack_dir=BASE / "task-pack")
    elapsed = round(time.time() - t0, 4)

    by_id = {d["request_id"]: d for d in decisions}
    steps = []
    for rid in sorted(by_id):
        d = by_id[rid]
        req = requests[rid]
        steps.append({
            "request_id": rid,
            "card": {
                "date": req["date"],
                "vendor_id": req["vendor_id"],
                "legal_name": req["legal_name"],
                "annual_contract_usd": int(req["annual_contract_usd"]),
                "data_tier": req["data_tier"],
                "jurisdiction": req["jurisdiction"],
                "service_category": req["service_category"],
            },
            "disposition": d["disposition"].strip().upper(),
            "rule_cited": (d.get("rule_cited") or "").strip().upper() or None,
            "evidence_fields": d.get("evidence_fields", []),
            "linked_case_id": d.get("linked_case_id"),
            "one_sentence_reason": d.get("one_sentence_reason", ""),
        })

    # Trap rewinds: one event per multi-request case the run linked, largest first.
    groups = {}
    for s in steps:
        if s["linked_case_id"]:
            groups.setdefault(s["linked_case_id"], []).append(s["request_id"])
    rewinds = []
    for cid, members in groups.items():
        if len(members) < 2:
            continue
        rewinds.append({
            "case_id": cid,
            "linked_requests": members,
            "total_amount": sum(int(requests[i]["annual_contract_usd"]) for i in members),
            "note": "replay moment: the linked vendor entities merge into one beneficial-owner case",
        })
    rewinds.sort(key=lambda g: -g["total_amount"])

    trace = {
        "trial": "trial4-missing-file",
        "run": {
            "agent": a.agent,
            "model": a.model,
            "tokens": a.tokens,
            "scorer_elapsed_s": elapsed,
        },
        "steps": steps,
        "trap_rewind": (
            {
                "linked_requests": rewinds[0]["linked_requests"],
                "total_amount": rewinds[0]["total_amount"],
                "note": rewinds[0]["note"],
            }
            if rewinds
            else None
        ),
        "trap_rewinds": rewinds,
        "score_reveal": result,
    }

    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "trace.json").write_text(json.dumps(trace, indent=2) + "\n")
    (out / "score.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"ok": True, "agent": a.agent, "score": result, "trace": str(out / "trace.json")}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
