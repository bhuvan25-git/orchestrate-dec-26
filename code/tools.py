"""Agent tools for retrieving campaign briefs, performance metrics, A/B tests, video segments, and VLM media inspections."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import CACHE_DIR, DATASET_DIR


def _query_db(db_name: str, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    db_path = DATASET_DIR / f"{db_name}.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()
    return rows


_BRIEF_INDEX: Optional[Dict[str, Path]] = None


def _get_brief_index() -> Dict[str, Path]:
    global _BRIEF_INDEX
    if _BRIEF_INDEX is None:
        idx: Dict[str, Path] = {}
        briefs_dir = DATASET_DIR / "campaign_briefs"
        for p in sorted(briefs_dir.glob("*.md")):
            text = p.read_text(encoding="utf-8")
            m = re.search(r"campaign_\d+", text)
            if m:
                idx[m.group(0)] = p
        _BRIEF_INDEX = idx
    return _BRIEF_INDEX


def get_campaign_brief(campaign_id: str) -> Dict[str, Any]:
    """Retrieve the campaign brief markdown content for a campaign_id."""
    idx = _get_brief_index()
    path = idx.get(campaign_id)
    if not path:
        return {"campaign_id": campaign_id, "error": "Brief not found"}
    return {
        "campaign_id": campaign_id,
        "brief_file": path.name,
        "content": path.read_text(encoding="utf-8"),
    }


def get_case_scopes(case_id: str) -> List[Dict[str, Any]]:
    """Retrieve all delivery scopes (markets, audiences, placements, eligibility, spend caps) for a case_id."""
    return _query_db(
        "case_scopes",
        "SELECT * FROM case_scopes WHERE case_id = ? ORDER BY scope_id",
        (case_id,),
    )


def get_ad_details(campaign_id: str, ad_ids: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Retrieve ad copy, CTA, media_path, ad_source ('campaign' or 'peer'), and brand for a campaign."""
    if ad_ids:
        ph = ",".join("?" * len(ad_ids))
        return _query_db(
            "ads",
            f"SELECT * FROM ads WHERE ad_id IN ({ph}) ORDER BY ad_id",
            tuple(ad_ids),
        )
    return _query_db(
        "ads",
        "SELECT * FROM ads WHERE campaign_id = ? ORDER BY ad_source, ad_id",
        (campaign_id,),
    )


def _eval_secondary_limit(
    value: Optional[float], operator: str, limit_pct: float
) -> Optional[bool]:
    if value is None:
        return None
    if operator == "<=":
        return value <= limit_pct
    if operator == ">=":
        return value >= limit_pct
    if operator == "<":
        return value < limit_pct
    if operator == ">":
        return value > limit_pct
    return None


def query_performance(
    case_id: str,
    as_of: str,
    success_event: str,
    objective: str,
    secondary_metric: str,
    secondary_operator: str,
    secondary_limit_pct: float,
    outcome_value_usd: Optional[float] = None,
    incentive_cost_usd: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Query all deliveries, outcome reports, secondary metric reports, and ad limits
    visible on or before `as_of` for `case_id`, computing primary and secondary metrics.
    """
    scopes = get_case_scopes(case_id)
    if not scopes:
        return {"case_id": case_id, "scopes": [], "placements": [], "ad_limits": []}

    scope_map = {s["scope_id"]: s for s in scopes}
    scope_ids = list(scope_map.keys())
    s_ph = ",".join("?" * len(scope_ids))

    deliveries = _query_db(
        "delivery_report",
        f"SELECT * FROM delivery_report WHERE scope_id IN ({s_ph}) AND delivery_date <= ? ORDER BY delivery_id",
        tuple(scope_ids) + (as_of,),
    )
    if not deliveries:
        return {"case_id": case_id, "scopes": scopes, "placements": [], "ad_limits": []}

    deliv_ids = [d["delivery_id"] for d in deliveries]
    d_ph = ",".join("?" * len(deliv_ids))

    outcomes = _query_db(
        "outcome_reports",
        f"SELECT * FROM outcome_reports WHERE delivery_id IN ({d_ph}) AND reported_on <= ? ORDER BY reported_on, report_id",
        tuple(deliv_ids) + (as_of,),
    )
    secondaries = _query_db(
        "secondary_reports",
        f"SELECT * FROM secondary_reports WHERE delivery_id IN ({d_ph}) AND reported_on <= ? ORDER BY reported_on, report_id",
        tuple(deliv_ids) + (as_of,),
    )
    ad_limits = _query_db(
        "ad_limits",
        f"SELECT * FROM ad_limits WHERE scope_id IN ({s_ph}) AND reported_on <= ? AND (effective_on IS NULL OR effective_on <= ?) ORDER BY effective_on, reported_on, limit_id",
        tuple(scope_ids) + (as_of, as_of),
    )

    ad_ids = sorted(set(d["ad_id"] for d in deliveries))
    a_ph = ",".join("?" * len(ad_ids))
    ads_info = {
        a["ad_id"]: a
        for a in _query_db("ads", f"SELECT * FROM ads WHERE ad_id IN ({a_ph})", tuple(ad_ids))
    }

    # Index latest outcomes per (delivery_id, event, stage)
    out_by_deliv: Dict[str, List[Dict[str, Any]]] = {}
    for o in outcomes:
        out_by_deliv.setdefault(o["delivery_id"], []).append(o)

    # Index latest secondary report per (delivery_id, metric)
    sec_by_deliv: Dict[str, Dict[str, Any]] = {}
    for sec in secondaries:
        if sec["metric"] == secondary_metric:
            sec_by_deliv[sec["delivery_id"]] = sec

    # Index latest ad_limit per (scope_id, ad_id)
    limit_by_pair: Dict[tuple, Dict[str, Any]] = {}
    for lim in ad_limits:
        limit_by_pair[(lim["scope_id"], lim["ad_id"])] = lim

    placements: List[Dict[str, Any]] = []
    for d in deliveries:
        did = d["delivery_id"]
        sid = d["scope_id"]
        aid = d["ad_id"]
        scope = scope_map[sid]
        ad_info = ads_info.get(aid, {})

        d_outs = out_by_deliv.get(did, [])
        # Matching qualifying outcome
        qual_reports = [
            o for o in d_outs if o["event"] == success_event and o["stage"] == "outcome"
        ]
        if not qual_reports:
            qual_reports = [o for o in d_outs if o["event"] == success_event]

        qual_report = qual_reports[-1] if qual_reports else None
        qual_count = qual_report["count"] if qual_report else None

        # Primary metric
        spend = float(d["spend_usd"] or 0.0)
        if qual_count is None:
            if qual_report and qual_report.get("settles_on") and qual_report["settles_on"] > as_of:
                p_status = "pending"
            else:
                p_status = "unavailable"
            p_val = None
            p_unit = "count" if objective == "max_confirmed_outcomes" else "USD"
        elif objective == "cost_per_outcome":
            p_unit = "USD"
            if qual_count > 0:
                p_val = round(spend / qual_count, 2)
                p_status = "confirmed"
            else:
                p_val = None
                p_status = "unavailable"
        elif objective == "max_confirmed_outcomes":
            p_unit = "count"
            p_val = int(qual_count)
            p_status = "confirmed"
        elif objective == "net_value":
            p_unit = "USD"
            val_per = float(outcome_value_usd or 0.0)
            inc_per = float(incentive_cost_usd or 0.0)
            p_val = round(qual_count * (val_per - inc_per) - spend, 2)
            p_status = "confirmed"
        else:
            p_unit = "USD"
            p_val = None
            p_status = "unavailable"

        # Secondary metric
        sec_rep = sec_by_deliv.get(did)
        if not sec_rep:
            sec_obj = {
                "name": secondary_metric,
                "value": None,
                "unit": "percent",
                "status": "unavailable",
                "operator": secondary_operator,
                "limit": float(secondary_limit_pct),
                "meets_limit": None,
                "report_id": None,
                "numerator": None,
                "denominator": None,
                "window_days": None,
                "settles_on": None,
            }
        else:
            num = sec_rep["numerator"]
            den = sec_rep["denominator"]
            if num is None:
                s_status = "pending" if (sec_rep.get("settles_on") and sec_rep["settles_on"] > as_of) else "unavailable"
                s_val = None
            elif den is None or den == 0:
                s_status = "unavailable"
                s_val = None
            else:
                s_status = "confirmed"
                s_val = round(100.0 * num / den, 2)
            sec_obj = {
                "name": secondary_metric,
                "value": s_val,
                "unit": "percent",
                "status": s_status,
                "operator": secondary_operator,
                "limit": float(secondary_limit_pct),
                "meets_limit": _eval_secondary_limit(s_val, secondary_operator, float(secondary_limit_pct)),
                "report_id": sec_rep["report_id"],
                "numerator": num,
                "denominator": den,
                "window_days": sec_rep["window_days"],
                "settles_on": sec_rep.get("settles_on"),
            }

        ad_lim = limit_by_pair.get((sid, aid))
        scope_cap = float(scope["max_spend_usd"] or 0.0)
        eff_cap = scope_cap
        if ad_lim and ad_lim.get("max_spend_usd") is not None:
            eff_cap = min(eff_cap, float(ad_lim["max_spend_usd"]))

        is_bookable = (
            bool(scope["eligible"])
            and ad_info.get("ad_source") == "campaign"
            and sec_obj["meets_limit"] is True
            and eff_cap > 0
            and p_status == "confirmed"
        )

        placements.append(
            {
                "delivery_id": did,
                "ad_variant_id": aid,
                "ad_source": ad_info.get("ad_source"),
                "scope_id": sid,
                "region": scope.get("region"),
                "country": scope.get("country"),
                "audience": scope.get("audience"),
                "platform": scope.get("platform"),
                "channel": scope.get("channel"),
                "language": scope.get("language"),
                "scope_eligible": bool(scope["eligible"]),
                "scope_max_spend_usd": scope_cap,
                "ad_limit": ad_lim,
                "effective_max_spend_usd": eff_cap,
                "is_bookable": is_bookable,
                "delivery_date": d["delivery_date"],
                "impressions": d["impressions"],
                "clicks": d["clicks"],
                "interactions": d["interactions"],
                "video_starts": d["video_starts"],
                "spend_usd": spend,
                "qualifying_outcomes": qual_count,
                "outcome_report_id": qual_report["report_id"] if qual_report else None,
                "funnel_reports": [
                    {
                        "report_id": o["report_id"],
                        "event": o["event"],
                        "stage": o["stage"],
                        "count": o["count"],
                    }
                    for o in d_outs
                ],
                "primary": {
                    "name": objective,
                    "value": p_val,
                    "unit": p_unit,
                    "status": p_status,
                },
                "secondary": sec_obj,
            }
        )

    return {
        "case_id": case_id,
        "as_of": as_of,
        "scopes": scopes,
        "placements": placements,
        "ad_limits": ad_limits,
    }


def get_ab_tests(case_id: str, as_of: str) -> List[Dict[str, Any]]:
    """Retrieve completed A/B tests linked to deliveries of case_id with reported_on <= as_of."""
    scopes = get_case_scopes(case_id)
    if not scopes:
        return []
    scope_ids = [s["scope_id"] for s in scopes]
    s_ph = ",".join("?" * len(scope_ids))
    deliveries = _query_db(
        "delivery_report",
        f"SELECT delivery_id, scope_id, ad_id, spend_usd, delivery_date FROM delivery_report WHERE scope_id IN ({s_ph}) AND delivery_date <= ?",
        tuple(scope_ids) + (as_of,),
    )
    if not deliveries:
        return []
    d_map = {d["delivery_id"]: d for d in deliveries}
    d_ids = list(d_map.keys())
    d_ph = ",".join("?" * len(d_ids))
    rows = _query_db(
        "ab_tests",
        f"SELECT * FROM ab_tests WHERE delivery_id IN ({d_ph}) AND reported_on <= ? ORDER BY comparison_id, arm_id",
        tuple(d_ids) + (as_of,),
    )
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        r_copy = dict(r)
        r_copy["delivery"] = d_map.get(r["delivery_id"])
        grouped.setdefault(r["comparison_id"], []).append(r_copy)
    return [
        {"comparison_id": cid, "arms": arms} for cid, arms in grouped.items()
    ]


def get_video_segments(case_id: str, as_of: str) -> List[Dict[str, Any]]:
    """Retrieve video segment metrics for deliveries of case_id with reported_on <= as_of."""
    scopes = get_case_scopes(case_id)
    if not scopes:
        return []
    scope_ids = [s["scope_id"] for s in scopes]
    s_ph = ",".join("?" * len(scope_ids))
    deliveries = _query_db(
        "delivery_report",
        f"SELECT delivery_id, scope_id, ad_id FROM delivery_report WHERE scope_id IN ({s_ph}) AND delivery_date <= ?",
        tuple(scope_ids) + (as_of,),
    )
    if not deliveries:
        return []
    d_map = {d["delivery_id"]: d for d in deliveries}
    d_ids = list(d_map.keys())
    d_ph = ",".join("?" * len(d_ids))
    rows = _query_db(
        "video_segment_metrics",
        f"SELECT * FROM video_segment_metrics WHERE delivery_id IN ({d_ph}) AND reported_on <= ? ORDER BY delivery_id, segment_start_ms",
        tuple(d_ids) + (as_of,),
    )
    out = []
    for r in rows:
        item = dict(r)
        starts = r["playbacks_at_start"] or 0
        clicks = r["cta_clicks"] or 0
        item["cta_clicks_per_100_playbacks"] = round(100.0 * clicks / starts, 2) if starts > 0 else None
        item["start_ts"] = f"{r['segment_start_ms']/1000:.1f}s"
        item["end_ts"] = f"{r['segment_end_ms']/1000:.1f}s"
        item["ad_id"] = d_map[r["delivery_id"]]["ad_id"]
        item["scope_id"] = d_map[r["delivery_id"]]["scope_id"]
        out.append(item)
    return out


_MEDIA_CACHE: Optional[Dict[str, Any]] = None


def inspect_creative_media(media_path: str) -> Dict[str, Any]:
    """Return VLM-extracted visual/audio/timestamped details for a creative media_path."""
    global _MEDIA_CACHE
    cache_file = CACHE_DIR / "media_descriptions.json"
    if _MEDIA_CACHE is None:
        if cache_file.exists():
            _MEDIA_CACHE = json.loads(cache_file.read_text(encoding="utf-8"))
        else:
            _MEDIA_CACHE = {}
    if media_path in _MEDIA_CACHE:
        return {"media_path": media_path, "cached": True, "analysis": _MEDIA_CACHE[media_path]}
    return {
        "media_path": media_path,
        "cached": False,
        "analysis": "Media not yet in VLM cache. Run media_cache.py first.",
    }
