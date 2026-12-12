"""End-to-end Evaluator for the Marketing Campaign Agent."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CODE_DIR = Path(__file__).resolve().parent.parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import build_decision_metrics, verify_allocations
from config import DATASET_DIR, EVAL_DIR, REPO_ROOT, TRACES_DIR
from tools import get_ab_tests, get_video_segments, query_performance


def _num_or_none(val: str | None) -> Optional[float]:
    if val is None or str(val).strip() == "":
        return None
    return float(val)


def evaluate_case(
    req: Dict[str, str],
    out_row: Dict[str, str],
    ref_row: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Evaluate a single prediction row on Evidence, Reasoning, and Decision."""
    case_id = req["case_id"]
    as_of = req["as_of"]
    budget_usd = float(req["budget_usd"])
    objective = req["objective"]
    success_event = req["success_event"]
    outcome_val = _num_or_none(req.get("outcome_value_usd"))
    incentive_cost = _num_or_none(req.get("incentive_cost_usd"))
    sec_metric = req["secondary_metric"]
    sec_op = req["secondary_operator"]
    sec_limit = float(req["secondary_limit_pct"])

    perf = query_performance(
        case_id=case_id,
        as_of=as_of,
        success_event=success_event,
        objective=objective,
        secondary_metric=sec_metric,
        secondary_operator=sec_op,
        secondary_limit_pct=sec_limit,
        outcome_value_usd=outcome_val,
        incentive_cost_usd=incentive_cost,
    )
    ab_tests = get_ab_tests(case_id, as_of)
    expected_dm = build_decision_metrics(perf)

    issues: List[str] = []
    warnings: List[str] = []

    # 1. JSON parsing
    try:
        allocs = json.loads(out_row["allocations_json"])
        unalloc = float(out_row["unallocated_budget_usd"])
        dm = json.loads(out_row["decision_metrics_json"])
        creatives = json.loads(out_row["creative_recommendations_json"])
        comps = json.loads(out_row["comparisons_json"])
        ev_refs = json.loads(out_row["evidence_refs_json"])
        rationale = (out_row.get("rationale") or "").strip()
    except Exception as e:
        return {
            "case_id": case_id,
            "verdict": "FAIL",
            "evidence_ok": False,
            "reasoning_ok": False,
            "decision_ok": False,
            "reason": f"JSON parse error: {e}",
        }

    # 2. Evidence checks
    evidence_ok = True
    if not isinstance(ev_refs, list) or len(ev_refs) == 0:
        evidence_ok = False
        issues.append("Missing evidence_refs_json entries.")
    else:
        for ref in ev_refs:
            if not isinstance(ref, dict) or not ref.get("source_id") or not ref.get("detail"):
                evidence_ok = False
                issues.append(f"Malformed evidence_ref: {ref}")
                break

    # Check trace if present
    trace_file = TRACES_DIR / f"{case_id}.json"
    trace_info = ""
    if trace_file.exists():
        tr = json.loads(trace_file.read_text(encoding="utf-8"))
        tool_calls = [s for s in tr.get("steps", []) if "tool_call" in s]
        trace_info = f"trace_steps={len(tr.get('steps', []))}, tool_calls={len(tool_calls)}"

    # 3. Reasoning checks
    reasoning_ok = True
    # Check decision_metrics_json matches expected DB counts/values
    exp_map = {(m["ad_variant_id"], m["scope"]["scope_id"]): m for m in expected_dm}
    got_map = {
        (m.get("ad_variant_id"), (m.get("scope") or {}).get("scope_id")): m
        for m in dm
        if isinstance(m, dict)
    }
    if set(exp_map.keys()) != set(got_map.keys()):
        reasoning_ok = False
        issues.append(
            f"decision_metrics_json placement mismatch: expected {len(exp_map)}, got {len(got_map)}."
        )
    else:
        for k, em in exp_map.items():
            gm = got_map[k]
            if em["primary"]["value"] != gm.get("primary", {}).get("value") or em["secondary"]["meets_limit"] != gm.get("secondary", {}).get("meets_limit"):
                reasoning_ok = False
                issues.append(f"Metric mismatch for {k}")
                break

    # Check creative_recommendations_json schema
    for cr in creatives:
        if not isinstance(cr, dict) or not cr.get("element") or not cr.get("proposed_change"):
            reasoning_ok = False
            issues.append(f"Creative recommendation missing element/proposed_change: {cr}")
            break

    # Check completed A/B tests are analyzed
    if ab_tests:
        analyzed_ids = {c.get("comparison_id") for c in comps if isinstance(c, dict) and c.get("status") == "analyzed"}
        for ab in ab_tests:
            if ab["comparison_id"] not in analyzed_ids:
                warnings.append(f"Completed A/B test {ab['comparison_id']} not marked analyzed in comparisons_json.")

    if not rationale:
        reasoning_ok = False
        issues.append("Empty rationale.")

    # 4. Decision checks
    plan_obj = {"allocations_json": allocs, "unallocated_budget_usd": unalloc}
    dec_ok, dec_errs = verify_allocations(plan_obj, perf, budget_usd)
    if not dec_ok:
        issues.extend(dec_errs)

    # Optional reference comparison (for sample_output.csv)
    ref_match = None
    if ref_row is not None:
        ref_allocs = json.loads(ref_row["allocations_json"])
        ref_set = {
            (a["ad_variant_id"], a["scope"]["scope_id"], round(float(a["allocation_usd"]), 2))
            for a in ref_allocs
        }
        got_set = {
            (a["ad_variant_id"], a["scope"]["scope_id"], round(float(a["allocation_usd"]), 2))
            for a in allocs
        }
        ref_match = (ref_set == got_set)
        if not ref_match:
            warnings.append(f"Differs from sample_output allocation: got {sorted(got_set)} vs ref {sorted(ref_set)}")

    if not evidence_ok or not reasoning_ok or not dec_ok:
        verdict = "FAIL"
    elif warnings:
        verdict = "WARN"
    else:
        verdict = "PASS"

    reason_parts = issues + warnings
    if not reason_parts:
        reason_parts.append(
            f"Valid evidence ({len(ev_refs)} refs), exact metrics ({len(dm)} placements), and compliant allocation (${sum(float(a['allocation_usd']) for a in allocs):.0f} funded, ${unalloc:.0f} unallocated)."
        )
    if trace_info:
        reason_parts.append(trace_info)

    return {
        "case_id": case_id,
        "verdict": verdict,
        "evidence_ok": evidence_ok,
        "reasoning_ok": reasoning_ok,
        "decision_ok": dec_ok,
        "ref_match": ref_match,
        "reason": "; ".join(reason_parts),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate Agent Predictions")
    parser.add_argument(
        "--requests",
        type=Path,
        default=DATASET_DIR / "marketing_requests.csv",
        help="Input requests CSV",
    )
    parser.add_argument(
        "--predictions",
        type=Path,
        default=REPO_ROOT / "output.csv",
        help="Agent output CSV",
    )
    parser.add_argument(
        "--reference",
        type=Path,
        default=None,
        help="Optional reference CSV (e.g. sample_output.csv)",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=EVAL_DIR / "evaluation.md",
        help="Output markdown report path",
    )
    args = parser.parse_args()

    with args.requests.open("r", encoding="utf-8") as f:
        reqs = list(csv.DictReader(f))
    with args.predictions.open("r", encoding="utf-8") as f:
        preds = {r["case_id"]: r for r in csv.DictReader(f)}

    refs: Dict[str, Dict[str, str]] = {}
    if args.reference and args.reference.exists():
        with args.reference.open("r", encoding="utf-8") as f:
            refs = {r["case_id"]: r for r in csv.DictReader(f)}

    results: List[Dict[str, Any]] = []
    for req in reqs:
        cid = req["case_id"]
        if cid not in preds:
            results.append(
                {
                    "case_id": cid,
                    "verdict": "FAIL",
                    "evidence_ok": False,
                    "reasoning_ok": False,
                    "decision_ok": False,
                    "ref_match": False if cid in refs else None,
                    "reason": "Missing prediction row in output CSV.",
                }
            )
            continue
        results.append(evaluate_case(req, preds[cid], refs.get(cid)))

    total = len(results)
    passed = sum(1 for r in results if r["verdict"] == "PASS")
    warned = sum(1 for r in results if r["verdict"] == "WARN")
    failed = sum(1 for r in results if r["verdict"] == "FAIL")
    ev_pass = sum(1 for r in results if r["evidence_ok"])
    rs_pass = sum(1 for r in results if r["reasoning_ok"])
    dc_pass = sum(1 for r in results if r["decision_ok"])

    lines = [
        "# Agent Evaluation Report",
        "",
        f"- **Total Cases Evaluated:** {total}",
        f"- **PASS:** {passed} ({100*passed/total:.1f}%)" if total else "- **PASS:** 0",
        f"- **WARN:** {warned}",
        f"- **FAIL:** {failed}",
        f"- **Evidence Check Pass:** {ev_pass}/{total}",
        f"- **Reasoning & Metrics Check Pass:** {rs_pass}/{total}",
        f"- **Decision & Constraints Check Pass:** {dc_pass}/{total}",
    ]
    if refs:
        ref_matches = sum(1 for r in results if r.get("ref_match") is True)
        lines.append(f"- **Exact Allocation Match vs Reference:** {ref_matches}/{len(refs)}")

    lines.extend(
        [
            "",
            "## Per-Case Verdicts",
            "",
            "| Case ID | Verdict | Evidence | Reasoning | Decision | Details |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    )
    for r in results:
        safe_reason = r["reason"].replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {r['case_id']} | {r['verdict']} | {'OK' if r['evidence_ok'] else 'FAIL'} | "
            f"{'OK' if r['reasoning_ok'] else 'FAIL'} | {'OK' if r['decision_ok'] else 'FAIL'} | {safe_reason} |"
        )

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"Evaluated {total} cases: PASS={passed}, WARN={warned}, FAIL={failed} -> {args.report}")


if __name__ == "__main__":
    main()
