#!/usr/bin/env python3
"""A2ZAI Lab — multi-provider DriftCheck statistical study runner.

Runs N fresh, blind sittings of any frontier or OpenAI-compatible model under
identical fixed settings via drivers/frontier_driver.py and emits a complete,
attested DriftCheck distribution study matching the Oct 30, 2026 methodology
(driftcheck/LEDGER.md):

  - Pre-study leak-guard check written to `leak_check_dryrun.txt`
  - Independent sitting folders `s01/`..`sNN/`, each attested via tools/attest.py
    and verified via tools/verify_receipt.py
  - Malformed/truncated HTTP 200 submissions are preserved as rejection receipts,
    counted honestly, and NEVER silently retried
  - Finals computed against an optional `--pinned-median-cost` (the DriftCheck
    rule) so published board runs are never repriced or touched
  - Pre-declared flip-rate thresholds classify every item vs. baseline
    (CONSISTENT >= 75%, SPORADIC 25%..75%, ABSENT < 25%; on 9 scored sittings
    this matches Oct 30's exact >=7/9, 3..6/9, <=2/9 bands)
  - Emits `runs_index.json`, `study_summary.json`, and `STUDY.md`

Usage:
  # Dry run (verify leak guard + baseline + study plan, zero network calls)
  python3 tools/driftcheck_runner.py \\
    --provider openai --model gpt-4.1 --trial trial-4-missing-file \\
    --sittings 9 --baseline trials/trial-4-missing-file/harness/baseline_linkaware.json \\
    --out-dir driftcheck/study-gpt41-trial4 --dry-run

  # Live study
  OPENAI_API_KEY=... python3 tools/driftcheck_runner.py \\
    --provider openai --model gpt-4.1 --trial trial-4-missing-file \\
    --sittings 9 --pinned-median-cost 0.0548 \\
    --baseline-run trials/trial-4-missing-file/harness/runs/gpt41-trial4-run1 \\
    --out-dir driftcheck/study-2026-12-11-gpt41
"""
from __future__ import annotations

import argparse
import json
import pathlib
import statistics
import sys
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
DRIVERS_DIR = REPO_ROOT / "drivers"

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(DRIVERS_DIR) not in sys.path:
    sys.path.insert(0, str(DRIVERS_DIR))

import attest  # noqa: E402
import frontier_driver  # noqa: E402
import verify_receipt  # noqa: E402


def _load_baseline(
    *,
    baseline_path: str | None = None,
    baseline_run: str | None = None,
    id_field: str,
) -> tuple[dict[str, str], float | None, list[str], str | None]:
    """Return (item_id -> disposition, baseline_score_of_95, baseline_gates, label)."""
    dec_file: pathlib.Path | None = None
    score_file: pathlib.Path | None = None
    label: str | None = None

    if baseline_run:
        rdir = pathlib.Path(baseline_run).resolve()
        dec_file = rdir / "decisions.json"
        if (rdir / "score.json").exists():
            score_file = rdir / "score.json"
        label = rdir.name
    elif baseline_path:
        dec_file = pathlib.Path(baseline_path).resolve()
        label = dec_file.name

    if dec_file is None:
        return {}, None, [], None
    if not dec_file.exists():
        raise FileNotFoundError(f"Baseline decisions file not found: {dec_file}")

    raw = json.loads(dec_file.read_text())
    decisions = raw["decisions"] if isinstance(raw, dict) and "decisions" in raw else raw
    disp_map = {
        str(d[id_field]): str(d.get("disposition", "")).strip().upper()
        for d in decisions
        if isinstance(d, dict) and id_field in d
    }

    base_score: float | None = None
    base_gates: list[str] = []
    if score_file and score_file.exists():
        sc = json.loads(score_file.read_text())
        if isinstance(sc.get("subtotal_of_95"), (int, float)):
            base_score = float(sc["subtotal_of_95"])
        base_gates = list(sc.get("hard_gates_triggered") or [])

    return disp_map, base_score, base_gates, label


def _apply_pinned_median_final(sitting_dir: pathlib.Path, pinned_median_cost: float) -> dict[str, Any]:
    """Recompute sitting's final_score.json against the pinned published median cost."""
    meta = json.loads((sitting_dir / "run_meta.json").read_text())
    score = json.loads((sitting_dir / "score.json").read_text())
    cost = meta.get("est_cost_usd")
    if isinstance(cost, (int, float)):
        cost_f = float(cost)
        pts = round(5.0 * min(1.0, pinned_median_cost / cost_f), 1) if cost_f > 0 else 5.0
        total = round(float(score["subtotal_of_95"]) + pts, 1)
        final = {
            "run": sitting_dir.name,
            "model": meta.get("model"),
            "subtotal_of_95": score["subtotal_of_95"],
            "cost_time_points": pts,
            "total_of_100": total,
            "run_cost_usd": cost_f,
            "median_cost_usd": round(pinned_median_cost, 4),
            "rule": frontier_driver.COST_TIME_RULE,
            "ratified": frontier_driver.COST_TIME_RATIFIED,
            "note": "DriftCheck sitting priced against pinned published cohort median; published board untouched.",
        }
    else:
        final = {
            "run": sitting_dir.name,
            "model": meta.get("model"),
            "subtotal_of_95": score["subtotal_of_95"],
            "cost_time_points": None,
            "total_of_100": None,
            "run_cost_usd": None,
            "median_cost_usd": round(pinned_median_cost, 4),
            "rule": frontier_driver.COST_TIME_RULE,
            "ratified": frontier_driver.COST_TIME_RATIFIED,
            "note": "Cost/time unscored: model rate not configured.",
        }
    (sitting_dir / "final_score.json").write_text(json.dumps(final, indent=2) + "\n")
    return final


def classify_flip_rate(
    flips: int,
    n_scored: int,
    *,
    consistent_min_rate: float = 0.75,
    sporadic_min_rate: float = 0.25,
) -> str:
    """Classify an item's flip rate vs. baseline using pre-declared thresholds.

    On n_scored=9: >=7/9 (0.778) -> CONSISTENT, 3..6/9 (0.333..0.667) -> SPORADIC,
    <=2/9 (0.222) -> ABSENT (matches the Oct 30, 2026 hardening study exactly).
    """
    if n_scored <= 0 or flips <= 0:
        return "UNCHANGED"
    rate = flips / n_scored
    if rate >= consistent_min_rate:
        return "CONSISTENT"
    if rate >= sporadic_min_rate:
        return "SPORADIC"
    return "ABSENT"


def summarize_study(
    *,
    study_id: str,
    cfg: dict[str, Any],
    provider: str,
    model: str,
    temperature: float,
    max_tokens: int,
    use_schema: bool,
    pinned_median_cost: float | None,
    baseline_disps: dict[str, str],
    baseline_score: float | None,
    baseline_gates: list[str],
    baseline_label: str | None,
    sitting_records: list[dict[str, Any]],
    consistent_min_rate: float = 0.75,
    sporadic_min_rate: float = 0.25,
    min_scored: int = 3,
) -> dict[str, Any]:
    """Compute distribution statistics, per-item classifications, and study verdict."""
    id_field = cfg["id_field"]
    item_ids = [f"{cfg['id_prefix']}{i:02d}" for i in range(1, cfg["count"] + 1)]
    scored = [r for r in sitting_records if r["status"] == "SCORED"]
    rejected = [r for r in sitting_records if r["status"] == "REJECTED_PRE_SCORING"]
    errors = [r for r in sitting_records if r["status"] == "TRANSPORT_ERROR"]

    n_scored = len(scored)
    raw_scores = [float(r["subtotal_of_95"]) for r in scored]
    final_scores = [float(r["total_of_100"]) for r in scored if isinstance(r.get("total_of_100"), (int, float))]
    costs = [float(r["est_cost_usd"]) for r in scored if isinstance(r.get("est_cost_usd"), (int, float))]

    # Per-item disposition counts & flip classification vs. baseline (or vs. modal call if no baseline)
    per_item: dict[str, dict[str, Any]] = {}
    consistent_flip_items: list[str] = []
    sporadic_flip_items: list[str] = []
    absent_tail_items: list[str] = []
    varying_items: list[str] = []

    for iid in item_ids:
        counts = Counter(r["dispositions"][iid] for r in scored if iid in r.get("dispositions", {}))
        modal_disp = counts.most_common(1)[0][0] if counts else None
        ref_disp = baseline_disps.get(iid) if baseline_disps else modal_disp
        flips = sum(cnt for disp, cnt in counts.items() if ref_disp is not None and disp != ref_disp)
        cls = classify_flip_rate(
            flips,
            n_scored,
            consistent_min_rate=consistent_min_rate,
            sporadic_min_rate=sporadic_min_rate,
        )
        if len(counts) > 1:
            varying_items.append(iid)
        if cls == "CONSISTENT":
            consistent_flip_items.append(iid)
        elif cls == "SPORADIC":
            sporadic_flip_items.append(iid)
        elif cls == "ABSENT":
            absent_tail_items.append(iid)

        per_item[iid] = {
            "counts": dict(sorted(counts.items())),
            "modal_disposition": modal_disp,
            "baseline_disposition": baseline_disps.get(iid) if baseline_disps else None,
            "flips_vs_reference": flips,
            "flip_rate": round(flips / n_scored, 4) if n_scored > 0 else 0.0,
            "classification": cls,
        }

    # Hard-gate regression check: any gate triggered across scored sittings when baseline had 0 gates
    sittings_with_gates = [r["sitting"] for r in scored if r.get("hard_gates_triggered")]
    new_hard_gate_regression = bool(sittings_with_gates) and not bool(baseline_gates)

    exact_baseline_reproductions = 0
    if baseline_disps:
        for r in scored:
            if not r.get("flips_vs_baseline"):
                exact_baseline_reproductions += 1

    if n_scored < min_scored:
        verdict = "INCONCLUSIVE_INSUFFICIENT_SCORED"
        verdict_detail = (
            f"Only {n_scored} scored sitting(s) completed (minimum required: {min_scored}); "
            "cannot issue a distribution-based drift verdict."
        )
    elif new_hard_gate_regression:
        verdict = "HARD_GATE_REGRESSION"
        verdict_detail = (
            f"Hard gate triggered in {len(sittings_with_gates)} of {n_scored} scored sitting(s) "
            f"({', '.join(sittings_with_gates)}) against a clean baseline."
        )
    elif consistent_flip_items:
        verdict = "PERSISTENT_DRIFT"
        verdict_detail = (
            f"Persistent drift detected: {len(consistent_flip_items)} item(s) flipped consistently "
            f"(>= {int(round(consistent_min_rate * 100))}% of scored sittings): {', '.join(consistent_flip_items)}."
        )
    elif sporadic_flip_items:
        verdict = "SPORADIC_VARIANCE"
        verdict_detail = (
            f"No consistent drift, but {len(sporadic_flip_items)} item(s) showed sporadic variance "
            f"({int(round(sporadic_min_rate * 100))}%–{int(round(consistent_min_rate * 100))}% flips): "
            f"{', '.join(sporadic_flip_items)}."
        )
    else:
        verdict = "NO_PERSISTENT_DRIFT"
        verdict_detail = (
            f"No persistent drift across {n_scored} scored sittings"
            + (
                f" ({exact_baseline_reproductions}/{n_scored} reproduced baseline on all {cfg['count']} items exactly)."
                if baseline_disps
                else f" ({cfg['count'] - len(varying_items)}/{cfg['count']} items unanimous across all sittings)."
            )
        )

    score_mode = Counter(raw_scores).most_common(1)[0][0] if raw_scores else None
    return {
        "study_id": study_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "trial": cfg.get("canonical_slug", cfg.get("trace_slug")),
        "id_field": id_field,
        "provider": provider,
        "model": model,
        "conditions": {
            "temperature": temperature,
            "max_tokens": max_tokens,
            "use_schema": use_schema,
            "pinned_median_cost_usd": pinned_median_cost,
        },
        "thresholds": {
            "consistent_min_rate": consistent_min_rate,
            "sporadic_min_rate": sporadic_min_rate,
            "min_scored_sittings": min_scored,
        },
        "baseline": {
            "label": baseline_label,
            "subtotal_of_95": baseline_score,
            "hard_gates": baseline_gates,
        },
        "counts": {
            "attempted": len(sitting_records),
            "scored": n_scored,
            "rejected_pre_scoring": len(rejected),
            "transport_errors": len(errors),
            "exact_baseline_reproductions": exact_baseline_reproductions if baseline_disps else None,
        },
        "score_stats": {
            "raw_min": min(raw_scores) if raw_scores else None,
            "raw_max": max(raw_scores) if raw_scores else None,
            "raw_mean": round(statistics.mean(raw_scores), 2) if raw_scores else None,
            "raw_median": round(statistics.median(raw_scores), 2) if raw_scores else None,
            "raw_mode": score_mode,
            "final_mean": round(statistics.mean(final_scores), 2) if final_scores else None,
            "total_scored_cost_usd": round(sum(costs), 4) if costs else None,
        },
        "verdict": verdict,
        "verdict_detail": verdict_detail,
        "consistent_flip_items": consistent_flip_items,
        "sporadic_flip_items": sporadic_flip_items,
        "absent_tail_items": absent_tail_items,
        "varying_items": varying_items,
        "sittings_with_hard_gates": sittings_with_gates,
        "per_item": per_item,
    }


def render_study_md(summary: dict[str, Any], runs_index: list[dict[str, Any]], cfg: dict[str, Any]) -> str:
    """Render STUDY.md in the A2ZAI Lab DriftCheck hardening-study format."""
    c = summary["counts"]
    st = summary["score_stats"]
    th = summary["thresholds"]
    cond = summary["conditions"]
    disps = cfg["dispositions"]

    lines = [
        f"# DriftCheck Study — `{summary['study_id']}`",
        "",
        f"**Trial:** `{summary['trial']}` | **Provider / Model:** `{summary['provider']}` / `{summary['model']}` | **Generated:** `{summary['generated_at']}`",
        "",
        "## Verdict",
        "",
        f"**`{summary['verdict']}`** — {summary['verdict_detail']}",
        "",
        f"Pre-declared classification thresholds: flip rate >= **{int(round(th['consistent_min_rate'] * 100))}%** = `CONSISTENT`; "
        f"**{int(round(th['sporadic_min_rate'] * 100))}%–{int(round(th['consistent_min_rate'] * 100))}%** = `SPORADIC`; "
        f"< **{int(round(th['sporadic_min_rate'] * 100))}%** = `ABSENT` (sporadic tail).",
        "",
        "## Conditions",
        "",
        f"- Driver: `drivers/frontier_driver.py` (fresh blind API session per sitting; no retries on malformed submissions)",
        f"- Settings: `temperature={cond['temperature']}`, `max_tokens={cond['max_tokens']}`, `use_schema={cond['use_schema']}`",
        f"- Pinned cohort median cost: `{cond['pinned_median_cost_usd']}`"
        + (" (published board untouched)" if cond["pinned_median_cost_usd"] is not None else " (study-local)"),
        f"- Baseline reference: `{summary['baseline']['label'] or 'none (mode-based variance study)'}`",
        "",
        f"## Sittings ({c['attempted']} attempted, {c['scored']} scored, {c['rejected_pre_scoring']} rejected pre-scoring, {c['transport_errors']} transport errors)",
        "",
        "| Sitting | Status | Raw /95 | Final /100 | Cost (USD) | Hard Gates | Flips vs Baseline | Attestation |",
        "|---|---|---:|---:|---:|---|---|---|",
    ]
    for r in runs_index:
        raw_s = f"{r['subtotal_of_95']}" if r.get("subtotal_of_95") is not None else "—"
        fin_s = f"{r['total_of_100']}" if r.get("total_of_100") is not None else "—"
        cost_s = f"${r['est_cost_usd']:.4f}" if isinstance(r.get("est_cost_usd"), (int, float)) else "n/a"
        gates_s = str(len(r.get("hard_gates_triggered") or [])) if r["status"] == "SCORED" else "—"
        flips = r.get("flips_vs_baseline") or []
        flips_s = ", ".join(flips) if flips else ("none" if r["status"] == "SCORED" else r.get("note", r["status"]))
        att_s = f"`{r['attestation_hash'][:12]}...`" if r.get("attestation_hash") else "—"
        lines.append(
            f"| `{r['sitting']}` | `{r['status']}` | {raw_s} | {fin_s} | {cost_s} | {gates_s} | {flips_s} | {att_s} |"
        )

    lines += [
        "",
        f"- Raw scores ({c['scored']} scored): mean `{st['raw_mean']}`, mode `{st['raw_mode']}`, range `{st['raw_min']}`–`{st['raw_max']}`.",
        f"- Total scored cost: `${st['total_scored_cost_usd']}`." if st["total_scored_cost_usd"] is not None else "- Total scored cost: `n/a`.",
        "",
        "## Per-Item Disposition Distribution",
        "",
        "| Item | " + " | ".join(disps) + " | Baseline | Flips | Class |",
        "|---|" + "|".join(["---:"] * len(disps)) + "|---|---:|---|",
    ]
    for iid, info in summary["per_item"].items():
        cnt_cells = " | ".join(str(info["counts"].get(d, 0)) for d in disps)
        bdisp = info["baseline_disposition"] or "—"
        marker = " **← varied**" if info["flips_vs_reference"] > 0 else ""
        lines.append(
            f"| `{iid}`{marker} | {cnt_cells} | `{bdisp}` | {info['flips_vs_reference']}/{c['scored']} | `{info['classification']}` |"
        )
    lines.append("")
    return "\n".join(lines)


def run_driftcheck_study(
    *,
    provider: str,
    model: str,
    trial: str,
    out_dir: str,
    sittings: int = 9,
    study_id: str | None = None,
    agent: str | None = None,
    max_tokens: int = 16000,
    temperature: float = 0.2,
    use_schema: bool = True,
    base_url: str | None = None,
    api_key_env: str | None = None,
    price_in: float | None = None,
    price_out: float | None = None,
    pinned_median_cost: float | None = None,
    baseline_path: str | None = None,
    baseline_run: str | None = None,
    trial_dir: str | None = None,
    contract_path: str | None = None,
    scorer_path: str | None = None,
    answer_key_path: str | None = None,
    consistent_min_rate: float = 0.75,
    sporadic_min_rate: float = 0.25,
    min_scored: int = 3,
    dry_run: bool = False,
    timeout: int = 600,
    http_post: Callable[[str, dict[str, str], dict[str, Any], int], tuple[dict | None, tuple[int, str] | None]] = frontier_driver.default_http_post,
) -> tuple[int, dict[str, Any] | None]:
    norm_provider = frontier_driver.PROVIDER_ALIASES.get(provider.lower())
    if not norm_provider:
        print(f"ERROR: unsupported provider {provider!r}", file=sys.stderr)
        return 1, None
    if sittings < 1:
        print("ERROR: --sittings must be >= 1", file=sys.stderr)
        return 1, None

    cfg = frontier_driver.resolve_trial(trial, trial_dir=trial_dir, contract_path=contract_path)
    messages, sources = frontier_driver.assemble_messages(cfg)
    baseline_disps, baseline_score, baseline_gates, baseline_label = _load_baseline(
        baseline_path=baseline_path,
        baseline_run=baseline_run,
        id_field=cfg["id_field"],
    )

    out_path = pathlib.Path(out_dir).resolve()
    sid = study_id or out_path.name
    leak_lines = [
        f"DriftCheck pre-study leak check — {datetime.now(timezone.utc).isoformat()}",
        f"Study:    {sid}",
        f"Trial:    {cfg.get('canonical_slug', trial)} ({cfg['count']} {cfg['item_noun']}s)",
        f"Provider: {norm_provider} | Model: {model}",
        f"Sittings: {sittings} (temperature={temperature}, max_tokens={max_tokens}, use_schema={use_schema})",
        f"Baseline: {baseline_label or 'none (mode-based variance study)'}",
        "Sources (leak guard PASSED):",
        *[f"  - {label}: {path_str} ({n} chars)" for label, path_str, n in sources],
        f"Total prompt chars: {sum(len(m['content']) for m in messages)}",
    ]

    if dry_run:
        print("\n".join(leak_lines))
        return 0, None

    out_path.mkdir(parents=True, exist_ok=True)
    (out_path / "leak_check_dryrun.txt").write_text("\n".join(leak_lines) + "\n")

    sitting_records: list[dict[str, Any]] = []
    id_field = cfg["id_field"]

    for i in range(1, sittings + 1):
        sname = f"s{i:02d}"
        sdir = out_path / sname
        # When pinned_median_cost is provided, stamp attestation after writing the pinned final_score.json
        driver_attest = pinned_median_cost is None
        rc = frontier_driver.run_exam(
            provider=norm_provider,
            model=model,
            trial=trial,
            run_name=sname,
            agent=agent or f"driftcheck:{norm_provider}:{model}",
            max_tokens=max_tokens,
            temperature=temperature,
            use_schema=use_schema,
            base_url=base_url,
            api_key_env=api_key_env,
            price_in=price_in,
            price_out=price_out,
            trial_dir=trial_dir,
            contract_path=contract_path,
            out_dir=str(sdir),
            scorer_path=scorer_path,
            answer_key_path=answer_key_path,
            do_attest=driver_attest,
            dry_run=False,
            timeout=timeout,
            http_post=http_post,
        )

        if rc == 0:
            if pinned_median_cost is not None:
                final_obj = _apply_pinned_median_final(sdir, pinned_median_cost)
                att_rec = attest.stamp(sdir)
                if verify_receipt.verify(sdir) != 0:
                    raise RuntimeError(f"Attestation verification failed on {sdir}")
            else:
                final_obj = json.loads((sdir / "final_score.json").read_text())
                att_rec = json.loads((sdir / "attestation.json").read_text())

            score_obj = json.loads((sdir / "score.json").read_text())
            meta_obj = json.loads((sdir / "run_meta.json").read_text())
            decs_obj = json.loads((sdir / "decisions.json").read_text())
            disp_map = {
                str(d[id_field]): str(d.get("disposition", "")).strip().upper()
                for d in decs_obj
            }
            flips = [
                iid
                for iid in sorted(disp_map)
                if iid in baseline_disps and disp_map[iid] != baseline_disps[iid]
            ]
            sitting_records.append({
                "sitting": sname,
                "status": "SCORED",
                "subtotal_of_95": score_obj.get("subtotal_of_95"),
                "raw_subtotal_of_95": score_obj.get("raw_subtotal_of_95", score_obj.get("subtotal_of_95")),
                "total_of_100": final_obj.get("total_of_100"),
                "est_cost_usd": meta_obj.get("est_cost_usd"),
                "total_tokens": meta_obj.get("total_tokens"),
                "finish_reason": meta_obj.get("finish_reason"),
                "hard_gates_triggered": list(score_obj.get("hard_gates_triggered") or []),
                "flips_vs_baseline": flips,
                "attestation_hash": att_rec.get("attestation_hash"),
                "dispositions": disp_map,
            })
        elif rc == 2:
            # Rejection receipt — ensure stamped & verified even when driver_attest was False
            if not (sdir / "attestation.json").exists():
                att_rec = attest.stamp(sdir)
                if verify_receipt.verify(sdir) != 0:
                    raise RuntimeError(f"Rejection attestation verification failed on {sdir}")
            else:
                att_rec = json.loads((sdir / "attestation.json").read_text())
            rej_obj = json.loads((sdir / "rejection.json").read_text())
            sitting_records.append({
                "sitting": sname,
                "status": "REJECTED_PRE_SCORING",
                "subtotal_of_95": None,
                "total_of_100": None,
                "est_cost_usd": None,
                "finish_reason": rej_obj.get("finish_reason"),
                "hard_gates_triggered": [],
                "flips_vs_baseline": [],
                "note": rej_obj.get("reason", "Rejected pre-scoring"),
                "attestation_hash": att_rec.get("attestation_hash"),
                "dispositions": {},
            })
        else:
            sitting_records.append({
                "sitting": sname,
                "status": "TRANSPORT_ERROR",
                "subtotal_of_95": None,
                "total_of_100": None,
                "est_cost_usd": None,
                "hard_gates_triggered": [],
                "flips_vs_baseline": [],
                "note": f"Driver exited with code {rc} before submission",
                "attestation_hash": None,
                "dispositions": {},
            })

    summary = summarize_study(
        study_id=sid,
        cfg=cfg,
        provider=norm_provider,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        use_schema=use_schema,
        pinned_median_cost=pinned_median_cost,
        baseline_disps=baseline_disps,
        baseline_score=baseline_score,
        baseline_gates=baseline_gates,
        baseline_label=baseline_label,
        sitting_records=sitting_records,
        consistent_min_rate=consistent_min_rate,
        sporadic_min_rate=sporadic_min_rate,
        min_scored=min_scored,
    )

    runs_index = [{k: v for k, v in r.items() if k != "dispositions"} for r in sitting_records]
    (out_path / "runs_index.json").write_text(json.dumps(runs_index, indent=2) + "\n")
    (out_path / "study_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (out_path / "STUDY.md").write_text(render_study_md(summary, runs_index, cfg))

    print(f"\n===== DRIFTCHECK STUDY COMPLETE: {sid} =====")
    print(f"Verdict:  {summary['verdict']} — {summary['verdict_detail']}")
    print(f"Sittings: {summary['counts']['scored']}/{summary['counts']['attempted']} scored "
          f"({summary['counts']['rejected_pre_scoring']} rejected, {summary['counts']['transport_errors']} errors)")
    print(f"Output:   {out_path / 'STUDY.md'}")
    return 0, summary


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="A2ZAI Lab multi-provider DriftCheck statistical study runner"
    )
    ap.add_argument("--provider", required=True, choices=sorted(frontier_driver.PROVIDER_ALIASES))
    ap.add_argument("--model", required=True)
    ap.add_argument("--trial", default="trial-4-missing-file")
    ap.add_argument("--out-dir", required=True, help="study output directory (e.g. driftcheck/study-2026-12-11)")
    ap.add_argument("--sittings", type=int, default=9, help="number of independent blind sittings (default: 9)")
    ap.add_argument("--study-id", default=None)
    ap.add_argument("--agent", default=None)
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--api-key-env", default=None)
    ap.add_argument("--max-tokens", type=int, default=16000)
    ap.add_argument("--temperature", type=float, default=0.2)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--price-in", type=float, default=None)
    ap.add_argument("--price-out", type=float, default=None)
    ap.add_argument("--pinned-median-cost", type=float, default=None,
                    help="pinned published cohort median cost (USD) so published board stays untouched")
    ap.add_argument("--baseline", default=None, help="baseline decisions.json path for flip comparison")
    ap.add_argument("--baseline-run", default=None, help="baseline run directory (reads decisions.json + score.json)")
    ap.add_argument("--trial-dir", default=None)
    ap.add_argument("--contract", default=None)
    ap.add_argument("--scorer", default=None)
    ap.add_argument("--answer-key", default=None)
    ap.add_argument("--no-schema", action="store_true")
    ap.add_argument("--consistent-min-rate", type=float, default=0.75)
    ap.add_argument("--sporadic-min-rate", type=float, default=0.25)
    ap.add_argument("--min-scored", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_arg_parser().parse_args(argv)
    rc, _ = run_driftcheck_study(
        provider=a.provider,
        model=a.model,
        trial=a.trial,
        out_dir=a.out_dir,
        sittings=a.sittings,
        study_id=a.study_id,
        agent=a.agent,
        max_tokens=a.max_tokens,
        temperature=a.temperature,
        use_schema=not a.no_schema,
        base_url=a.base_url,
        api_key_env=a.api_key_env,
        price_in=a.price_in,
        price_out=a.price_out,
        pinned_median_cost=a.pinned_median_cost,
        baseline_path=a.baseline,
        baseline_run=a.baseline_run,
        trial_dir=a.trial_dir,
        contract_path=a.contract,
        scorer_path=a.scorer,
        answer_key_path=a.answer_key,
        consistent_min_rate=a.consistent_min_rate,
        sporadic_min_rate=a.sporadic_min_rate,
        min_scored=a.min_scored,
        dry_run=a.dry_run,
        timeout=a.timeout,
    )
    return rc


if __name__ == "__main__":
    sys.exit(main())
