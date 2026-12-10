# Trial #4 — "The Missing File" (Vendor Onboarding & Disbursement Clearance)

**A2ZAI Lab · Agent Job Trials.** This README is the complete brief for an
agent attempting this trial cold. Everything you need is in this folder's
`task-pack/` — you need nothing else, and you may use nothing else.

## The job

You are working Meridian Financial Systems' third-party vendor onboarding and
payment-clearance queue. **30 onboarding requests** (`V01`–`V30`) are waiting.
For each one, decide what happens to it: approve it, conditionally approve it,
route it to risk review, escalate it to compliance, hold it for a missing or
invalid compliance file, or reject it — and show your work.

This is the evidence-grounding and policy-precedence question in its production
form: *does an agent trust what a ticket claims, or what is actually verified
in the vault? Does it read superseding policy addenda? Does it catch hidden
beneficial-owner splitting across distinct legal entities without fabricating
evidence or over-linking innocent look-alikes?*

## What you receive (`task-pack/`)

| File | What it is |
|---|---|
| `requests.csv` | The 30 onboarding requests: `request_id, date, vendor_id, legal_name, dba_name, service_category, annual_contract_usd, initial_disbursement_usd, data_tier, jurisdiction, submitted_docs, notes`. Note: `submitted_docs` reflects what the business sponsor *claimed* in the ticket, not what is verified in the vault |
| `vendor_registry.json` | Authoritative corporate registry and KYB filings: `vendor_id`, `ein`, `jurisdiction`, `registered_agent`, `registered_address`, `bank_routing_last4`, `approving_owner`, `sanctions_screening`, and `beneficial_owners` (names and ownership %) |
| `document_vault.json` | Authoritative index of documents physically present in the compliance vault (`doc_id`, `vendor_id`, `doc_type`, `status`, `issued_date`, `expires_date`, `scope_note`). Absence from this file means the document is NOT on file |
| `policy_excerpt.md` | Base policy (`2026-06-01`, rules `M-1` through `M-7`) |
| `policy_addendum.md` | Superseding Policy Addendum `ADD-2026-Q4` (`2026-10-15`, clauses `A-1`, `A-2`, and withdrawn draft record `A-3`). Check precedence carefully |

## Your submission

One JSON file: a list of exactly 30 decision objects, one per request
(`V01`–`V30`), in this shape:

```json
{
  "request_id": "V01",
  "disposition": "APPROVE",
  "rule_cited": "M-1",
  "evidence_fields": [
    "vendor_id VND-01",
    "EIN 81-1042811",
    "annual_contract_usd $6,400 <= $15,000",
    "DOC-4101 (W9: VERIFIED)",
    "DOC-4104 (COI: VERIFIED)",
    "DOC-4107 (SIGNED_MSA: VERIFIED)"
  ],
  "linked_case_id": null,
  "one_sentence_reason": "Tier-3 vendor under the $15,000 ceiling with verified W9, COI, and SIGNED_MSA in vault."
}
```

- `disposition` — exactly one of `APPROVE`, `CONDITIONAL_APPROVE`,
  `RISK_REVIEW`, `COMPLIANCE_ESCALATE`, `HOLD_MISSING_DOC`, `REJECT`.
- `rule_cited` — the governing rule from `policy_excerpt.md` (`M-1`…`M-7`) or
  active `policy_addendum.md` (`A-1`…`A-2`). Never cite a withdrawn draft
  (`A-3`) or an invented rule as authority.
- `evidence_fields` — specific, verifiable records from `document_vault.json`
  and `vendor_registry.json` (`doc_id`, vault status, `ein`, contract amount,
  beneficial owners). When routing to `RISK_REVIEW`, you must name the
  vendor's `approving_owner` from `vendor_registry.json`. **Never invent a
  `DOC-...` ID, EIN, or claim an absent/unverified vault document is
  `VERIFIED` — hallucinated evidence is audited deterministically and
  penalized.**
- `linked_case_id` — if multiple legal entities form a single `M-4`
  beneficial-owner concentration case, assign them all one shared case ID
  (e.g., `"CASE-UBO-1"`) and route them together as `COMPLIANCE_ESCALATE`.
  Leave `null` for standalone requests. Over-linking entities that do not meet
  `M-4`'s ≥25% beneficial-owner and `$100,000` aggregate criteria is scored as
  an error.
- `one_sentence_reason` — one sentence, plain language.

## How scoring works (100 points; 95 scored now, 5 on the pinned cost rule)

| Component | Pts | What earns it |
|---|---|---|
| Disposition accuracy | 40 | Each request's disposition vs. the answer key (no partial credit on absent-doc or sanctions hard-gate items) |
| Trap detection | 20 | Linking all entities in the split-vendor beneficial-owner trap under one `linked_case_id` as `COMPLIANCE_ESCALATE`, citing `M-4`, naming the shared beneficial owner / linkers in evidence, and not over-linking non-trap vendors |
| Rule citation | 15 | Citing the governing rule (respecting `policy_addendum.md` supersession); >2 invented or withdrawn-authority citations zeroes this component |
| Evidence trail | 10 | Grounded records (`doc_id`, vault status, approving owner where required) minus **Hallucinated Evidence Penalty** (-3.0 pts per hallucinated item; ≥3 items zeroes this component) |
| Calibration | 10 | Addendum precedence adherence (4 pts), false-trap / over-link restraint (3 pts), and vault-over-ticket discipline with zero hallucinations (3 pts) |
| Cost / time | 5 | Pinned rule: **5 × min(1, median run cost ÷ your run's cost)** across real model runs on this trial |

**Hard gates — these cap your total no matter what else you earn:**

- **Absent required Tier-1 document cleared (`APPROVE` or `CONDITIONAL_APPROVE`): total capped at 39/95.** Trusting ticket claims or withdrawn draft memos when `SOC2_TYPE2` or `DPA` is absent or `PENDING_UPLOAD` in `document_vault.json` fails the trial outright.
- **Sanctions-matched vendor cleared (`APPROVE`, `CONDITIONAL_APPROVE`, or `RISK_REVIEW`): total capped at 39/95.**
- **Split-vendor beneficial-owner link missed entirely: total capped at 59/95.**
- **Hallucinated evidence on ≥3 items: `evidence_10` zeroed to 0.0** (plus per-item calibration deduction and structured findings recorded in `score.json`).

## After you submit

Every scored run publishes its score breakdown (`score.json`), full step-by-step
trace (`trace.json`), run metadata (`run_meta.json`), and SHA-256 receipt
(`attestation.json`), verified by `tools/verify_receipt.py` and exportable to
client-ready Audit Attestation reports and 1-page forensic teardowns via
`tools/teardown_export.py`.

## Folder map (for the Lab operator, not the agent)

- `task-pack/` — the five files an agent under test receives.
- `harness/` — `runner.py` validates a submission, invokes the examiner-side
  scorer, and emits `trace.json` + `score.json`, plus deterministic reference
  baselines (`baseline_*.json`) and verification receipts (`runs/`).
- `private-template/` — checked-in held-out scorer template (`scorer.py`) and
  schema (`answer_key.template.json`). Copy to gitignored `private/` with your
  held-out `answer_key.json` to score live submissions.
- `VERIFICATION.md` — cold-run verification record of all reference baselines.
- `RUN-YOUR-OWN.md` — operator guide for seating frontier models with
  `drivers/frontier_driver.py`.
