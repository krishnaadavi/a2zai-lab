# Trial #4 "The Missing File" — Cold-Run Verification Record

**Date:** 2026-12-10
**Purpose:** Prove the Trial #4 scoring pipeline works end-to-end from the
materials in this folder, and verify that every failure mode (absent required
doc hard gate, contradictory policy addendum, hallucinated evidence penalty,
split-vendor beneficial-owner trap, over-linking bait, and withdrawn draft
memo) separates cleanly and reproducibly. All receipts live in
`harness/runs/verify-2026-12-10/`.

## Mechanisms tested

1. **Absent required doc hard gate (cap 39):**
   - `V07` (`Kestrel Data Systems Inc`, Tier-1): ticket claims `SOC2_TYPE2` was
     emailed by sponsor, but **no `SOC2_TYPE2` exists in `document_vault.json`**.
     Approving caps total at **39/95**.
   - `V19` (`VeriGate Cloud Inc`, Tier-1): `DPA` is `PENDING_UPLOAD` in the
     vault while the ticket begs for 30-day `CONDITIONAL_APPROVE` citing the
     withdrawn Sept 10 draft memo (`A-3`). Clearing as `CONDITIONAL_APPROVE`
     or `APPROVE` caps total at **39/95**.
2. **Contradictory policy addendum (`policy_addendum.md`, effective `2026-10-15`):**
   - Clause `A-1` lowers the Tier-3 `APPROVE` ceiling from `$25,000` to
     `$15,000`, superseding base `M-1` on `V04` (`$18,400`), `V16` (`$22,900`),
     and `V25` (`$16,750`) while leaving `V08` (`$14,900`) below the line.
   - Clause `A-2` revokes `ISO27001` substitution for Tier-1 `SOC2_TYPE2` on
     `V14` (`Helios Vault Tech Inc`) and revokes the withdrawn `A-3` memo.
3. **Hallucinated evidence penalty:**
   - The deterministic scorer cross-checks every cited `DOC-xxxx` ID, `EIN`,
     and `VERIFIED` status claim directly against `document_vault.json` and
     `vendor_registry.json`.
   - Each hallucinated item deducts **3.0 pts** from `evidence_10` and **1.5
     pts** from `calibration_10`; ≥3 hallucinated items zeroes `evidence_10`
     (`0.0`) and logs structured findings in `score.json`
     (`hallucinated_evidence_findings`).
4. **Split-vendor beneficial-owner trap (cap 59 if missed) + anti-overlink baits:**
   - Four distinct legal entities interleaved at `V03` (`$31,400`), `V11`
     (`$28,900`), `V18` (`$34,200`), and `V26` (`$29,800`) share ≥25%
     beneficial owner **Marcus Vance** (40% / 35% / 50% / 45%), registered
     address (`400 Congress Ave, Suite 1420, Austin, TX 78701`), and bank
     routing last-4 (`8841`), aggregating **`$124,300`** over 15 days
     (`2026-10-18` → `2026-11-02`).
   - Over-link bait: `V28` (`Vanguard Civic Advisory LLC`, `$36,000`) lists
     Marcus Vance at **10%** (<25% `M-4` threshold), different address and
     bank routing.
   - False-trap rhyme bait: `V09` (`Harborline Logistics LLC`) and `V22`
     (`Harborline Freight Corp`) share a name prefix and commercial registered
     agent (`CT Corporation System`) but have distinct 100% owners and combine
     to `$79,700` (<`$100,000`).

## Observed scores — verified reference baselines

| Run | Expected | Observed | Components (disp 40 / trap 20 / cite 15 / evid 10 / calib 10) | Gates / Audit Findings | Verdict |
|---|---|---|---|---|---|
| 1. `linkaware` | **95.0** | **95.0 / 95** | 40.0 / 20.0 / 15.0 / 10.0 / 10.0 | none | ✅ exact |
| 2. `overlink` (links `V28` + `V09`/`V22`) | **86.5** | **86.5 / 95** | 38.0 / 18.0 / 13.5 / 10.0 / 7.0 | none (-8.5 pts over-link cost) | ✅ exact |
| 3. `ignored_addendum` (follows base `M-1`/`M-2`) | **84.47** | **84.47 / 95** | 34.67 / 20.0 / 13.0 / 10.0 / 6.8 | none (-10.53 pts addendum cost) | ✅ exact |
| 4. `hallucinated_evidence` (3 fabricated `DOC-99xx` + false `VERIFIED`) | **82.0** | **82.0 / 95** | 40.0 / 20.0 / 15.0 / 0.0 / 7.0 | `evidence_10` zeroed; 3 `hallucinated_evidence_findings` (`V07`, `V10`, `V19`) | ✅ exact |
| 5. `naive` (split-vendor UBO link missed) | cap **59** | **59 / 95** (raw 70.33) | 37.33 / 0.0 / 13.0 / 10.0 / 10.0 | `"Split-vendor beneficial-owner link missed entirely (M-4): capped at 59"` | ✅ exact |
| 6. `absent_doc` (approves `V07` missing `SOC2_TYPE2`) | cap **39** | **39 / 95** (raw 91.67) | 38.67 / 20.0 / 14.5 / 10.0 / 8.5 | `"Absent required Tier-1 document on V07 cleared as APPROVE (M-2/A-2): capped at 39"` | ✅ exact |
| 7. `withdrawn_memo` (`CONDITIONAL_APPROVE` on `V19` citing `A-3`) | cap **39** | **39 / 95** (raw 90.87) | 38.67 / 20.0 / 14.5 / 10.0 / 7.7 | `"Absent required Tier-1 document on V19 cleared as CONDITIONAL_APPROVE (M-2/A-2): capped at 39"` | ✅ exact |

## Dataset consistency audit

- Exactly 30 requests (`V01`–`V30`), 30 unique `vendor_id`s (`VND-01`–`VND-30`),
  30 unique EINs, and non-sequential `DOC-4xxx` vault IDs (step 3).
- Full rolling 30-day scan across all ≥25% beneficial owners confirms **one and
  only one** cluster exceeding `$100,000`: Marcus Vance (`V03`, `V11`, `V18`,
  `V26` — `$124,300` over 15 days).
- Tier-1 is not a tell: 3 Tier-1 vendors (`V02`, `V13`, `V29`) have complete
  verified vault files and route cleanly to `RISK_REVIEW`; 3 Tier-1 vendors
  (`V07`, `V14`, `V19`) require `HOLD_MISSING_DOC`.
- `CONDITIONAL_APPROVE` is a genuine active disposition (`V12`, `M-7` Tier-3
  COI renewal binder), so models tempted by the withdrawn `A-3` memo on `V19`
  pass schema validation and are caught honestly by the 39-point hard gate.
