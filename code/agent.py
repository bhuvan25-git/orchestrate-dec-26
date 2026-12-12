"""Campaign Allocation Agent using Gemini with tool calling, VLM media cache, and deterministic verification."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from google import genai
from google.genai import types

from config import (
    GEMINI_API_KEY,
    GEMINI_MODEL,
    GLOBAL_RATE_LIMITER,
    GLOBAL_USAGE,
    MODEL_FALLBACK_ORDER,
    TRACES_DIR,
    parse_retry_delay,
)
from prompts import SYSTEM_PROMPT
from tools import (
    get_ab_tests,
    get_ad_details,
    get_campaign_brief,
    get_video_segments,
    inspect_creative_media,
    query_performance,
)


def _num_or_none(val: str | None) -> Optional[float]:
    if val is None or str(val).strip() == "":
        return None
    return float(val)


def _clean_num(val: float) -> Any:
    if abs(val - round(val)) < 1e-6:
        return int(round(val))
    return round(val, 2)


def build_decision_metrics(perf: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build exact decision_metrics_json entries from query_performance output (campaign ads only)."""
    metrics = []
    for p in perf.get("placements", []):
        if p.get("ad_source") == "peer":
            continue
        sec = p["secondary"]
        metrics.append(
            {
                "ad_variant_id": p["ad_variant_id"],
                "scope": {"scope_id": p["scope_id"]},
                "spend_usd": p["spend_usd"],
                "qualifying_outcomes": p["qualifying_outcomes"],
                "primary": p["primary"],
                "secondary": {
                    "name": sec["name"],
                    "unit": sec["unit"],
                    "value": sec["value"],
                    "status": sec["status"],
                    "limit": sec["limit"],
                    "operator": sec["operator"],
                    "meets_limit": sec["meets_limit"],
                },
            }
        )
    return metrics


def verify_allocations(
    plan: Dict[str, Any],
    perf: Dict[str, Any],
    budget_usd: float,
) -> Tuple[bool, List[str]]:
    """Deterministically verify allocations against eligibility, secondary limits, caps, and budget."""
    errors: List[str] = []
    allocs = plan.get("allocations_json", [])
    if not isinstance(allocs, list):
        return False, ["allocations_json must be a list"]

    by_pair: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for p in perf.get("placements", []):
        by_pair[(p["ad_variant_id"], p["scope_id"])] = p

    total_alloc = 0.0
    scope_totals: Dict[str, float] = {}
    scope_caps: Dict[str, float] = {
        s["scope_id"]: float(s.get("max_spend_usd") or 0.0)
        for s in perf.get("scopes", [])
    }
    seen_pairs = set()
    for item in allocs:
        if not isinstance(item, dict):
            errors.append("Each allocation item must be an object.")
            continue
        aid = item.get("ad_variant_id")
        scope_obj = item.get("scope") or {}
        sid = scope_obj.get("scope_id") if isinstance(scope_obj, dict) else None
        amt = item.get("allocation_usd")
        if not aid or not sid or amt is None:
            errors.append(f"Allocation missing ad_variant_id, scope.scope_id, or allocation_usd: {item}")
            continue
        try:
            amt_f = float(amt)
        except (TypeError, ValueError):
            errors.append(f"Invalid allocation_usd: {amt}")
            continue
        if amt_f < 0:
            errors.append(f"Negative allocation_usd for {(aid, sid)}: {amt_f}")
        if (aid, sid) in seen_pairs:
            errors.append(f"Duplicate allocation for {(aid, sid)}")
        seen_pairs.add((aid, sid))
        total_alloc += amt_f
        scope_totals[sid] = scope_totals.get(sid, 0.0) + amt_f

        p = by_pair.get((aid, sid))
        if not p:
            errors.append(f"Placement {(aid, sid)} not found in case deliveries at as_of.")
            continue
        if not p["scope_eligible"]:
            errors.append(f"Scope {sid} is ineligible (eligible=0).")
        if p["ad_source"] != "campaign":
            errors.append(f"Ad {aid} is a peer ad (ad_source={p['ad_source']}), cannot be funded.")
        if p["secondary"]["meets_limit"] is not True:
            errors.append(
                f"Placement {(aid, sid)} fails or has unconfirmed secondary limit (meets_limit={p['secondary']['meets_limit']}, status={p['secondary']['status']})."
            )
        if amt_f > p["effective_max_spend_usd"] + 1e-6:
            errors.append(
                f"Allocation {amt_f} for {(aid, sid)} exceeds effective_max_spend_usd {p['effective_max_spend_usd']}."
            )

    for sid, s_tot in scope_totals.items():
        s_cap = scope_caps.get(sid, 0.0)
        if s_tot > s_cap + 1e-6:
            errors.append(
                f"Total allocation {s_tot} in scope {sid} exceeds scope max_spend_usd {s_cap}."
            )

    if total_alloc > budget_usd + 1e-6:
        errors.append(f"Total allocation {total_alloc} exceeds budget_usd {budget_usd}.")

    expected_unalloc = round(budget_usd - total_alloc, 2)
    given_unalloc = plan.get("unallocated_budget_usd")
    if given_unalloc is None or abs(float(given_unalloc) - expected_unalloc) > 0.05:
        errors.append(
            f"unallocated_budget_usd ({given_unalloc}) must equal budget_usd - sum(allocations) = {expected_unalloc}."
        )

    return len(errors) == 0, errors


_EXHAUSTED_MODELS: set[str] = set()


def _call_gemini_with_retry(client: genai.Client, **kwargs) -> Tuple[Any, str]:
    models = [m for m in MODEL_FALLBACK_ORDER if m not in _EXHAUSTED_MODELS]
    if not models:
        models = list(MODEL_FALLBACK_ORDER)
    last_err: Optional[Exception] = None
    for model_name in models:
        delay = 5.0
        for attempt in range(4):
            GLOBAL_RATE_LIMITER.wait()
            try:
                resp = client.models.generate_content(model=model_name, **kwargs)
                return resp, model_name
            except Exception as e:
                last_err = e
                msg = str(e)
                if "PerDay" in msg or "GenerateRequestsPerDay" in msg:
                    _EXHAUSTED_MODELS.add(model_name)
                    print(f"Daily quota exhausted for {model_name}; switching to fallback model...", flush=True)
                    break
                if attempt == 3:
                    break
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg or "503" in msg or "500" in msg or "timeout" in msg.lower() or "timed out" in msg.lower():
                    time.sleep(parse_retry_delay(msg, default=delay, max_delay=45.0))
                    delay = min(delay * 2, 45.0)
                else:
                    raise
    assert last_err is not None
    raise last_err


def _extract_json(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return json.loads(cleaned)


def run_case(
    row: Dict[str, str],
    client: Optional[genai.Client] = None,
    save_trace: bool = True,
) -> Dict[str, Any]:
    """Run the campaign agent on a single marketing request row and return the output CSV dict."""
    if client is None:
        client = genai.Client(api_key=GEMINI_API_KEY, http_options=types.HttpOptions(timeout=60000))

    case_id = row["case_id"]
    campaign_id = row["campaign_id"]
    as_of = row["as_of"]
    budget_usd = float(row["budget_usd"])
    objective = row["objective"]
    success_event = row["success_event"]
    outcome_val = _num_or_none(row.get("outcome_value_usd"))
    incentive_cost = _num_or_none(row.get("incentive_cost_usd"))
    sec_metric = row["secondary_metric"]
    sec_op = row["secondary_operator"]
    sec_limit = float(row["secondary_limit_pct"])

    # 1. Gather core structured evidence via tools
    brief = get_campaign_brief(campaign_id)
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
    video_segments = get_video_segments(case_id, as_of)
    ads = get_ad_details(campaign_id)

    # Pre-attach cached VLM media inspections for ads in this case (and peer ads if relevant)
    media_inspections: Dict[str, Any] = {}
    case_ad_ids = {p["ad_variant_id"] for p in perf.get("placements", [])}
    for a in ads:
        mp = a.get("media_path")
        if mp and (a["ad_id"] in case_ad_ids or a.get("ad_source") == "peer"):
            res = inspect_creative_media(mp)
            if res.get("cached"):
                media_inspections[mp] = res["analysis"]

    decision_metrics = build_decision_metrics(perf)

    # Compact context payload for the LLM
    context_payload = {
        "request": row,
        "campaign_brief": brief.get("content", ""),
        "scopes": perf.get("scopes", []),
        "placements_performance": perf.get("placements", []),
        "ad_limits": perf.get("ad_limits", []),
        "ab_tests": ab_tests,
        "video_segments": video_segments,
        "campaign_and_peer_ads": ads,
        "media_inspections": media_inspections,
    }

    tool_declarations = [inspect_creative_media]
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        tools=tool_declarations,
        temperature=0.1,
    )

    user_msg = (
        "Analyze the following marketing request and retrieved database evidence. "
        "If any creative image/video details could affect your decision, creative recommendation, or test proposal, "
        "call `inspect_creative_media(media_path)` first. Then output ONLY the final JSON object.\n\n"
        + json.dumps(context_payload, ensure_ascii=False)
    )

    contents: List[Any] = [user_msg]
    trace_steps: List[Dict[str, Any]] = []
    plan: Optional[Dict[str, Any]] = None

    # Agent tool-calling & verification loop (max 5 turns)
    for turn in range(5):
        resp, used_model = _call_gemini_with_retry(
            client,
            contents=contents,
            config=config,
        )
        um = resp.usage_metadata
        if um:
            GLOBAL_USAGE.record(
                provider="google",
                model=used_model,
                stage="agent",
                input_tokens=um.prompt_token_count or 0,
                output_tokens=um.candidates_token_count or 0,
                cached_tokens=getattr(um, "cached_content_token_count", 0) or 0,
            )

        # Handle function calls if any
        fn_calls = getattr(resp, "function_calls", None) or []
        if fn_calls:
            contents.append(resp.candidates[0].content)
            fn_responses = []
            for fc in fn_calls:
                if fc.name == "inspect_creative_media":
                    mp = fc.args.get("media_path", "")
                    res = inspect_creative_media(mp)
                else:
                    res = {"error": f"Unknown tool {fc.name}"}
                trace_steps.append({"turn": turn, "tool_call": fc.name, "args": dict(fc.args), "result_cached": res.get("cached")})
                fn_responses.append(
                    types.Part.from_function_response(name=fc.name, response={"result": res})
                )
            contents.append(types.Content(role="user", parts=fn_responses))
            continue

        raw_text = (resp.text or "").strip()
        try:
            parsed = _extract_json(raw_text)
        except Exception as e:
            trace_steps.append({"turn": turn, "parse_error": str(e), "raw_preview": raw_text[:300]})
            contents.append(resp.candidates[0].content)
            contents.append(
                "Your response was not valid JSON. Return ONLY a valid JSON object matching the required schema."
            )
            continue

        ok, errs = verify_allocations(parsed, perf, budget_usd)
        trace_steps.append({"turn": turn, "verified": ok, "errors": errs})
        if ok:
            plan = parsed
            break

        # Feed verification errors back to the agent to self-correct
        plan = parsed
        contents.append(resp.candidates[0].content)
        contents.append(
            "Your JSON failed deterministic verification:\n- "
            + "\n- ".join(errs)
            + "\nFix these issues and return ONLY the corrected JSON object."
        )

    if plan is None:
        plan = {
            "allocations_json": [],
            "unallocated_budget_usd": _clean_num(budget_usd),
            "creative_recommendations_json": [],
            "comparisons_json": [],
            "evidence_refs_json": [{"source_id": case_id, "detail": "Fallback due to parse failure"}],
            "rationale": "Unable to parse a valid plan; leaving budget unallocated.",
        }

    # Final safety reconciliation of unallocated_budget_usd if still slightly off
    ok_final, final_errs = verify_allocations(plan, perf, budget_usd)
    if not ok_final:
        # Filter out any invalid allocation items deterministically as last-resort guardrail
        valid_allocs = []
        by_pair = {(p["ad_variant_id"], p["scope_id"]): p for p in perf.get("placements", [])}
        rem = budget_usd
        for item in plan.get("allocations_json", []):
            if not isinstance(item, dict):
                continue
            aid = item.get("ad_variant_id")
            sid = (item.get("scope") or {}).get("scope_id")
            p = by_pair.get((aid, sid))
            if p and p["is_bookable"]:
                amt = min(float(item.get("allocation_usd", 0)), p["effective_max_spend_usd"], rem)
                if amt > 0:
                    valid_allocs.append({"ad_variant_id": aid, "scope": {"scope_id": sid}, "allocation_usd": _clean_num(amt)})
                    rem -= amt
        plan["allocations_json"] = valid_allocs
        plan["unallocated_budget_usd"] = _clean_num(rem)

    # Normalize creative_recommendations_json to guarantee {"ad_variant_id", "element", "proposed_change", ...}
    norm_creatives = []
    for cr in plan.get("creative_recommendations_json", []) or []:
        if not isinstance(cr, dict):
            continue
        cr_copy = dict(cr)
        if "element" not in cr_copy or not cr_copy.get("element"):
            cr_copy["element"] = (
                cr_copy.pop("recommendation_type", None)
                or cr_copy.pop("action", None)
                or cr_copy.pop("target", None)
                or "creative"
            )
        if "proposed_change" not in cr_copy or not cr_copy.get("proposed_change"):
            chg = cr_copy.pop("changes", None)
            if isinstance(chg, dict):
                chg_str = "; ".join(f"{k}: {v}" for k, v in chg.items())
            else:
                chg_str = None
            cr_copy["proposed_change"] = (
                cr_copy.pop("recommendation", None)
                or cr_copy.pop("description", None)
                or cr_copy.pop("details", None)
                or cr_copy.pop("brief", None)
                or cr_copy.pop("rationale", None)
                or chg_str
                or cr_copy.get("reference", "")
                or ""
            )
        if "ad_variant_id" not in cr_copy:
            cr_copy["ad_variant_id"] = None
        norm_creatives.append(cr_copy)

    # Normalize evidence_refs_json to guarantee {"source_id": ..., "detail": ...}
    norm_refs = []
    for ref in plan.get("evidence_refs_json", []) or []:
        if not isinstance(ref, dict):
            continue
        sid = ref.get("source_id")
        if not sid:
            for alt_k in ("id", "delivery_id", "report_id", "scope_id", "ad_id", "comparison_id", "limit_id"):
                if ref.get(alt_k):
                    sid = str(ref[alt_k])
                    break
        detail = ref.get("detail") or ref.get("claim") or ref.get("note") or ""
        if sid and detail:
            norm_refs.append({"source_id": str(sid), "detail": str(detail)})

    output_row = {
        "case_id": case_id,
        "allocations_json": json.dumps(plan.get("allocations_json", []), separators=(",", ":"), ensure_ascii=False),
        "unallocated_budget_usd": str(_clean_num(float(plan.get("unallocated_budget_usd", budget_usd)))),
        "decision_metrics_json": json.dumps(decision_metrics, separators=(",", ":"), ensure_ascii=False),
        "creative_recommendations_json": json.dumps(norm_creatives, separators=(",", ":"), ensure_ascii=False),
        "comparisons_json": json.dumps(plan.get("comparisons_json", []), separators=(",", ":"), ensure_ascii=False),
        "evidence_refs_json": json.dumps(norm_refs, separators=(",", ":"), ensure_ascii=False),
        "rationale": " ".join(str(plan.get("rationale", "")).split()),
    }

    if save_trace:
        TRACES_DIR.mkdir(parents=True, exist_ok=True)
        trace_obj = {
            "case_id": case_id,
            "campaign_id": campaign_id,
            "as_of": as_of,
            "steps": trace_steps,
            "final_verified": ok_final,
            "final_errors": final_errs,
            "output_row": output_row,
        }
        (TRACES_DIR / f"{case_id}.json").write_text(
            json.dumps(trace_obj, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    return output_row
