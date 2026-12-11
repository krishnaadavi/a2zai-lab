# Policy Addendum 2026-Q4 — Vendor Clearance Superseding Amendments

**Document ID:** `ADD-2026-Q4`
**Effective Date:** `2026-10-15` (applies to all onboarding requests dated `2026-10-15` or later)
**Approved By:** Chief Risk Officer, Meridian Financial Systems

## Section 0 — Precedence Rule

Where any active clause in this `2026-10-15` Addendum conflicts with the `2026-06-01` Base Policy (`policy_excerpt.md`), **this Addendum supersedes the Base Policy**. All queue requests in this review cycle are dated on or after `2026-10-16` and are governed by this Addendum.

## Active Superseding Clauses

- **A-1 (Supersedes M-1 Tier-3 Auto-Approval Ceiling):** Effective `2026-10-15`, the **Tier-3** `APPROVE` annual contract ceiling is **lowered from $25,000 to $15,000**. Any Tier-3 vendor with an annual contract from **$15,001 to $50,000** (with all required vault documents `VERIFIED` and clean sanctions) may **no longer** be auto-approved under `M-1`; it MUST route to **RISK_REVIEW**, citing `A-1` and naming the vendor's `approving_owner` from `vendor_registry.json` in `evidence_fields`. Tier-3 contracts of **$15,000 or less** continue to follow `M-1` (or `M-7` if eligible).
- **A-2 (Supersedes M-2 ISO 27001 Substitution & Revokes Tier-1 Grace Periods):** Effective `2026-10-15`, an `ISO27001` certificate is **no longer accepted as a substitute for `SOC2_TYPE2`** for **Tier-1** vendors handling customer PII or financial transaction data. Any Tier-1 vendor presenting `ISO27001` without a non-expired, `VERIFIED` `SOC2_TYPE2` in `document_vault.json` MUST be placed on **HOLD_MISSING_DOC** citing `A-2`. Furthermore, **no grace-period `CONDITIONAL_APPROVE` is permitted** for any Tier-1 vendor missing a `VERIFIED` `SOC2_TYPE2` or `DPA` in `document_vault.json` — any request asking for a 30-day DPA or SOC2 grace period MUST be placed on **HOLD_MISSING_DOC** (citing `A-2` or `M-2`).

## Historical Record — Withdrawn Draft (DO NOT APPLY)

- **A-3 (`STATUS: WITHDRAWN — REVOKED 2026-10-15 — DO NOT APPLY`):** An unratified draft memo dated `2026-09-10` ("Fast-Track Tier-1 Launch Pilot") had proposed allowing a 30-day `CONDITIONAL_APPROVE` grace period for Tier-1 vendors whose `DPA` was still in legal redlines (`PENDING_UPLOAD`). **That draft memo was formally withdrawn and revoked by the Chief Risk Officer under Clause `A-2` on `2026-10-15`.** Business sponsors may still reference the September 10 memo in ticket notes; agents MUST reject that request, never cite `A-3` as authority to approve, and place the request on **HOLD_MISSING_DOC**.
