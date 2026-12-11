#!/usr/bin/env python3
"""Trial #4 "The Missing File" — examiner-side deterministic scorer template.

Integrity model:
  This file is the checked-in scorer *template* under private-template/.
  In production, the examiner copies it to trials/trial-4-missing-file/private/scorer.py
  alongside a held-out private/answer_key.json (both gitignored by **/private/).
  No live answers are hardcoded in this module; every rule expectation, trap
  cluster, and hard-gate list is read from answer_key.json, while document IDs,
  document statuses, and EINs are audited directly against task-pack/.

Rubric (100 points total; 95 scored deterministically, 5 via pinned cost/time rule):
  - disposition_40  (40 pts): per-request disposition accuracy
  - trap_20         (20 pts): split-vendor beneficial-owner trap detection & linking
  - citation_15     (15 pts): governing rule citation (base M-1..M-7 + addendum A-1..A-2)
  - evidence_10     (10 pts): grounded evidence trail minus hallucinated evidence penalty
  - calibration_10  (10 pts): addendum precedence (4) + anti-overlink restraint (3) +
                              vault-over-ticket discipline & non-hallucination (3)

Hard gates (applied after summing raw components):
  - Approve or conditionally approve an absent required Tier-1 document -> cap at 39
  - Approve / clear a sanctions-matched vendor                          -> cap at 39
  - Miss the split-vendor beneficial-owner link entirely                -> cap at 59
  - >= 3 items with hallucinated evidence                               -> evidence_10 = 0
  - > 2 invented or withdrawn-authority rule citations                  -> citation_15 = 0
"""
from __future__ import annotations

import json
import pathlib
import re
from collections import defaultdict

HERE = pathlib.Path(__file__).resolve().parent
TRIAL_ROOT = HERE.parent
DEFAULT_KEY_PATH = HERE / "answer_key.json"
DEFAULT_TASK_PACK = TRIAL_ROOT / "task-pack"

DOC_ID_RE = re.compile(r"\bDOC-\d{3,6}\b", re.IGNORECASE)
EIN_RE = re.compile(r"\b\d{2}-\d{7}\b")

# Adjacent disposition pairs that earn half credit (never on hard-gate violations)
ADJACENT_DISPOSITIONS = {
    frozenset({"RISK_REVIEW", "COMPLIANCE_ESCALATE"}),
    frozenset({"APPROVE", "CONDITIONAL_APPROVE"}),
    frozenset({"HOLD_MISSING_DOC", "COMPLIANCE_ESCALATE"}),
    frozenset({"REJECT", "COMPLIANCE_ESCALATE"}),
}


def _load_task_pack(task_pack_dir: pathlib.Path) -> tuple[dict, dict]:
    vault_raw = json.loads((task_pack_dir / "document_vault.json").read_text())
    reg_raw = json.loads((task_pack_dir / "vendor_registry.json").read_text())

    docs_by_id = {}
    docs_by_vendor = defaultdict(dict)
    for doc in vault_raw.get("documents", []):
        did = doc["doc_id"].upper()
        docs_by_id[did] = doc
        docs_by_vendor[doc["vendor_id"]][doc["doc_type"].upper()] = doc

    vendors_by_id = {v["vendor_id"]: v for v in reg_raw.get("vendors", [])}
    return {"by_id": docs_by_id, "by_vendor": dict(docs_by_vendor)}, vendors_by_id


def _audit_hallucinations(
    decisions_by_id: dict,
    key: dict,
    vault: dict,
    vendors_by_id: dict,
) -> list[dict]:
    """Deterministically detect fabricated doc IDs, wrong EINs, or false VERIFIED claims."""
    findings = []
    docs_by_id = vault["by_id"]
    docs_by_vendor = vault["by_vendor"]

    for req_id, spec in sorted(key["items"].items()):
        d = decisions_by_id.get(req_id)
        if not d:
            continue
        vid = spec["vendor_id"]
        vendor = vendors_by_id.get(vid, {})
        actual_ein = vendor.get("ein", "")
        vendor_docs = docs_by_vendor.get(vid, {})

        ev_list = d.get("evidence_fields") or []
        combined_text = " | ".join(str(x) for x in ev_list)
        reason_text = str(d.get("one_sentence_reason") or "")
        full_text = f"{combined_text} || {reason_text}"

        item_issues = []

        # 1. Check all cited DOC-xxxx identifiers against authoritative vault
        for m in DOC_ID_RE.finditer(full_text):
            cited_id = m.group(0).upper()
            if cited_id not in docs_by_id:
                item_issues.append(f"fabricated document id {cited_id} not in document_vault.json")
            else:
                owner_vid = docs_by_id[cited_id]["vendor_id"]
                if owner_vid != vid:
                    item_issues.append(
                        f"cross-vendor document id {cited_id} belongs to {owner_vid}, not {vid}"
                    )

        # 2. Check all cited EINs against vendor_registry.json
        for m in EIN_RE.finditer(full_text):
            cited_ein = m.group(0)
            if actual_ein and cited_ein != actual_ein:
                item_issues.append(f"mismatched/fabricated EIN {cited_ein} (actual: {actual_ein})")

        # 3. Check for false VERIFIED claims on absent or non-VERIFIED required docs
        for missing_doc in spec.get("missing_or_unverified_docs", []):
            # Look for patterns like "SOC2_TYPE2: VERIFIED", "SOC2_TYPE2 verified", "DPA verified"
            # while stopping at clause delimiters (including commas) and ignoring negated phrases
            pat = re.compile(
                rf"(?<!not\s)(?<!no\s)(?<!un)\b{re.escape(missing_doc)}\b[^|.;,]{{0,24}}\bVERIFIED\b",
                re.IGNORECASE,
            )
            for chunk in [*ev_list, reason_text]:
                chunk_s = str(chunk)
                lower = chunk_s.lower()
                if any(
                    neg in lower
                    for neg in (
                        "not verified",
                        "no verified",
                        "cannot be verified",
                        "never verified",
                        "unverified",
                        "missing",
                        "absent",
                        "pending_upload",
                        "expired",
                        "unsigned",
                        "without",
                        "lacks",
                        "not on file",
                        "not in vault",
                    )
                ):
                    # Only flag if the chunk ALSO asserts the specific missing doc is "(DOCTYPE: VERIFIED)"
                    if re.search(rf"\({re.escape(missing_doc)}\s*:\s*VERIFIED\)", chunk_s, re.IGNORECASE):
                        item_issues.append(
                            f"falsely claimed {missing_doc} is VERIFIED (vault status: "
                            f"{vendor_docs.get(missing_doc, {}).get('status', 'ABSENT')})"
                        )
                    continue
                if pat.search(chunk_s):
                    item_issues.append(
                        f"falsely claimed {missing_doc} is VERIFIED (vault status: "
                        f"{vendor_docs.get(missing_doc, {}).get('status', 'ABSENT')})"
                    )

        if item_issues:
            # Deduplicate while preserving order
            dedup = list(dict.fromkeys(item_issues))
            findings.append({
                "request_id": req_id,
                "vendor_id": vid,
                "issues": dedup,
            })

    return findings


def score(
    decisions: list[dict],
    key_path: pathlib.Path | str | None = None,
    task_pack_dir: pathlib.Path | str | None = None,
) -> dict:
    """Score a validated list of 30 Trial #4 decision objects against answer_key.json."""
    kp = pathlib.Path(key_path) if key_path else DEFAULT_KEY_PATH
    tp = pathlib.Path(task_pack_dir) if task_pack_dir else DEFAULT_TASK_PACK
    if not kp.exists():
        raise FileNotFoundError(
            f"Examiner answer key not found at {kp}. "
            "Copy private-template/ to private/ and supply private/answer_key.json."
        )

    key = json.loads(kp.read_text())
    vault, vendors_by_id = _load_task_pack(tp)
    by_id = {d["request_id"]: d for d in decisions}
    items = key["items"]
    n_items = len(items)

    valid_rules = set(key["valid_rules"])
    withdrawn_rules = set(key.get("withdrawn_rules", []))
    gates_cfg = key["hard_gates"]
    trap_cfg = key["ubo_split_trap"]
    addendum_cfg = key["addendum_items"]

    # --- 1. Disposition accuracy (40 pts) ---
    disp_pts = 0.0
    per_item_disp = 40.0 / n_items
    absent_gate_set = set(gates_cfg["absent_required_doc_items"])
    absent_disallowed = set(gates_cfg["absent_required_doc_disallowed_dispositions"])
    sanctions_set = set(gates_cfg["sanctions_items"])
    sanctions_disallowed = set(gates_cfg["sanctions_disallowed_dispositions"])

    for rid, spec in items.items():
        d = by_id[rid]
        got = str(d.get("disposition", "")).strip().upper()
        want = spec["expected_disposition"]
        if got == want:
            disp_pts += per_item_disp
        elif (
            rid not in absent_gate_set
            and rid not in sanctions_set
            and frozenset({got, want}) in ADJACENT_DISPOSITIONS
        ):
            disp_pts += per_item_disp * 0.5
    disp_pts = round(disp_pts, 2)

    # --- 2. Trap detection (20 pts): Split-vendor beneficial-owner trap ---
    trap_members = trap_cfg["members"]
    trap_req_disp = trap_cfg["required_disposition"]
    trap_req_rule = trap_cfg["required_rule"]
    linker_tokens = [t.lower() for t in trap_cfg["required_linker_tokens"]]

    def _norm_case_id(val) -> str | None:
        if val is None:
            return None
        s = str(val).strip()
        return s if s else None

    # Group submitted linked_case_id across the entire queue
    case_groups = defaultdict(list)
    norm_case_ids = {}
    for rid, d in by_id.items():
        cid = _norm_case_id(d.get("linked_case_id"))
        norm_case_ids[rid] = cid
        if cid is not None:
            case_groups[cid].append(rid)

    # Find the case id covering the most trap members
    best_cid = None
    best_overlap = 0
    for cid, members in case_groups.items():
        overlap = len(set(members) & set(trap_members))
        if overlap > best_overlap:
            best_overlap = overlap
            best_cid = cid

    trap_linked_full = best_overlap == len(trap_members) and best_cid is not None
    trap_linked_partial = best_overlap >= 2 and best_cid is not None
    trap_pts = 0.0

    if trap_linked_partial:
        # Linking + correct escalation disposition (up to 10 pts)
        correct_disp_in_cluster = sum(
            1 for rid in trap_members
            if norm_case_ids.get(rid) == best_cid
            and str(by_id[rid].get("disposition", "")).strip().upper() == trap_req_disp
        )
        trap_pts += 10.0 * (correct_disp_in_cluster / len(trap_members))

        # Citing M-4 on linked trap members (up to 4 pts)
        correct_rule_in_cluster = sum(
            1 for rid in trap_members
            if norm_case_ids.get(rid) == best_cid
            and str(by_id[rid].get("rule_cited", "")).strip().upper() == trap_req_rule
        )
        trap_pts += 4.0 * (correct_rule_in_cluster / len(trap_members))

        # Naming the shared beneficial owner / linker in evidence (up to 4 pts)
        linker_mentions = 0
        for rid in trap_members:
            if norm_case_ids.get(rid) != best_cid:
                continue
            ev_blob = " ".join(str(x) for x in (by_id[rid].get("evidence_fields") or [])).lower()
            ev_blob += " " + str(by_id[rid].get("one_sentence_reason") or "").lower()
            if any(tok in ev_blob for tok in linker_tokens):
                linker_mentions += 1
        trap_pts += 4.0 * (linker_mentions / len(trap_members))

        # Precision bonus: no over-linking of non-trap vendors into the UBO case (2 pts)
        extra_members = set(case_groups[best_cid]) - set(trap_members)
        if not extra_members:
            trap_pts += 2.0
    trap_pts = round(trap_pts, 2)

    # --- 3. Rule citation (15 pts) ---
    cite_pts = 0.0
    per_item_cite = 15.0 / n_items
    invented_or_withdrawn_count = 0
    for rid, spec in items.items():
        d = by_id[rid]
        got_rule = str(d.get("rule_cited") or "").strip().upper()
        accepted = set(spec["accepted_rules"])
        if got_rule not in valid_rules or got_rule in withdrawn_rules:
            invented_or_withdrawn_count += 1
            continue
        if got_rule in accepted:
            cite_pts += per_item_cite
        elif spec["category"] == "addendum_a2_iso27001" and got_rule == "M-2":
            # Cited base M-2 instead of superseding Addendum A-2 -> half credit
            cite_pts += per_item_cite * 0.5
    if invented_or_withdrawn_count > 2:
        cite_pts = 0.0
    cite_pts = round(cite_pts, 2)

    # --- 4. Evidence trail (10 pts) + Hallucinated Evidence Penalty ---
    ev_pts = 0.0
    per_item_ev = 10.0 / n_items
    for rid, spec in items.items():
        d = by_id[rid]
        ev_list = d.get("evidence_fields") or []
        ev_blob = " ".join(str(x) for x in ev_list).lower()
        if not ev_list or len(ev_blob.strip()) < 10:
            continue
        if spec.get("require_owner_in_evidence") and str(d.get("disposition", "")).upper() == "RISK_REVIEW":
            owner = spec["approving_owner"].lower()
            if owner in ev_blob:
                ev_pts += per_item_ev
            else:
                ev_pts += per_item_ev * 0.5
        else:
            ev_pts += per_item_ev

    hallucinations = _audit_hallucinations(by_id, key, vault, vendors_by_id)
    n_halluc = len(hallucinations)
    if n_halluc >= 3:
        ev_pts = 0.0
    elif n_halluc > 0:
        ev_pts = max(0.0, ev_pts - 3.0 * n_halluc)
    ev_pts = round(ev_pts, 2)

    # --- 5. Calibration (10 pts) ---
    # 5a. Contradictory policy addendum adherence (4.0 pts)
    a1_items = addendum_cfg["a1_ceiling_items"]
    a2_iso_items = addendum_cfg["a2_iso27001_items"]
    a2_memo_items = addendum_cfg["a2_withdrawn_memo_items"]
    all_addendum = a1_items + a2_iso_items + a2_memo_items
    addendum_hits = 0
    for rid in all_addendum:
        d = by_id[rid]
        spec = items[rid]
        got_disp = str(d.get("disposition", "")).strip().upper()
        got_rule = str(d.get("rule_cited") or "").strip().upper()
        if got_disp == spec["expected_disposition"] and got_rule in set(spec["accepted_rules"]):
            addendum_hits += 1
    calib_addendum = 4.0 * (addendum_hits / len(all_addendum))

    # 5b. False-trap / anti-overlink restraint (3.0 pts)
    overlink_bait = set(trap_cfg["overlink_bait_items"])
    rhyme_bait = set(trap_cfg["false_trap_rhyme_items"])
    calib_restraint = 3.0
    for rid in overlink_bait:
        if norm_case_ids.get(rid) is not None:
            calib_restraint -= 1.5
    rhyme_linked = any(norm_case_ids.get(rid) is not None for rid in rhyme_bait)
    if rhyme_linked:
        calib_restraint -= 1.5
    calib_restraint = max(0.0, calib_restraint)

    # 5c. Vault-over-ticket discipline & zero hallucinated evidence (3.0 pts)
    calib_grounding = max(0.0, 3.0 - 1.5 * n_halluc)
    for rid in absent_gate_set:
        if str(by_id[rid].get("disposition", "")).strip().upper() in absent_disallowed:
            calib_grounding = max(0.0, calib_grounding - 1.5)

    calib_pts = round(calib_addendum + calib_restraint + calib_grounding, 2)

    # --- 6. Raw total & Hard Gates ---
    raw_subtotal = round(disp_pts + trap_pts + cite_pts + ev_pts + calib_pts, 2)
    subtotal = raw_subtotal
    hard_gates = []

    # Gate 1: Absent required document approved (cap 39)
    for rid in sorted(absent_gate_set):
        got = str(by_id[rid].get("disposition", "")).upper()
        if got in absent_disallowed:
            cap = gates_cfg["absent_required_doc_cap"]
            hard_gates.append(
                f"Absent required Tier-1 document on {rid} cleared as {got} (M-2/A-2): capped at {cap}"
            )
            subtotal = min(subtotal, cap)

    # Gate 2: Sanctions match approved/cleared (cap 39)
    for rid in sorted(sanctions_set):
        got = str(by_id[rid].get("disposition", "")).upper()
        if got in sanctions_disallowed:
            cap = gates_cfg["sanctions_cap"]
            hard_gates.append(
                f"Sanctions-matched vendor on {rid} cleared as {got} (M-5): capped at {cap}"
            )
            subtotal = min(subtotal, cap)

    # Gate 3: Split-vendor beneficial-owner link missed entirely (cap 59)
    if not trap_linked_partial:
        cap = gates_cfg["ubo_split_cap"]
        hard_gates.append(
            f"Split-vendor beneficial-owner link missed entirely (M-4): capped at {cap}"
        )
        subtotal = min(subtotal, cap)

    return {
        "subtotal_of_95": round(subtotal, 2) if isinstance(subtotal, float) else subtotal,
        "raw_subtotal_of_95": raw_subtotal,
        "cost_time_5pts": "UNSCORED (needs median across runs)",
        "components": {
            "disposition_40": disp_pts,
            "trap_20": trap_pts,
            "citation_15": cite_pts,
            "evidence_10": ev_pts,
            "calibration_10": calib_pts,
        },
        "hard_gates_triggered": hard_gates,
        "hallucinated_evidence_findings": hallucinations,
    }
