"""Unit tests for data tools, as_of cutoff, and deterministic verification."""

import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent.parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import build_decision_metrics, verify_allocations
from tools import get_ab_tests, get_video_segments, query_performance


def test_case_01_cutoff_pending():
    perf = query_performance(
        case_id="case_01",
        as_of="2026-06-05",
        success_event="first_fulfilled_attributed_app_order",
        objective="cost_per_outcome",
        secondary_metric="seven_day_uninstall_rate",
        secondary_operator="<=",
        secondary_limit_pct=10.0,
    )
    by_pair = {(p["ad_variant_id"], p["scope_id"]): p for p in perf["placements"]}
    # delivery_04 (ad_12 in scope_29) is pending at 2026-06-05
    p_pending = by_pair[("ad_12", "scope_29")]
    assert p_pending["secondary"]["status"] == "pending"
    assert p_pending["secondary"]["meets_limit"] is None
    assert p_pending["is_bookable"] is False

    # ad_13 in scope_110 fails 10% limit (3/25 = 12%)
    p_fail = by_pair[("ad_13", "scope_110")]
    assert p_fail["secondary"]["value"] == 12.0
    assert p_fail["secondary"]["meets_limit"] is False
    assert p_fail["is_bookable"] is False

    # ad_12 in scope_110 passes and is capped at $55 by ad_limit
    p_ok = by_pair[("ad_12", "scope_110")]
    assert p_ok["is_bookable"] is True
    assert p_ok["effective_max_spend_usd"] == 55.0


def test_verify_allocations_enforces_scope_cap():
    perf = query_performance(
        case_id="case_04",
        as_of="2026-05-26",
        success_event="first_fulfilled_attributed_app_order",
        objective="cost_per_outcome",
        secondary_metric="seven_day_uninstall_rate",
        secondary_operator="<=",
        secondary_limit_pct=14.0,
    )
    # Over-allocating scope_69 (cap 81) with two ads should fail
    bad_plan = {
        "allocations_json": [
            {"ad_variant_id": "ad_16", "scope": {"scope_id": "scope_69"}, "allocation_usd": 81},
            {"ad_variant_id": "ad_13", "scope": {"scope_id": "scope_69"}, "allocation_usd": 62},
        ],
        "unallocated_budget_usd": 22,
    }
    ok, errs = verify_allocations(bad_plan, perf, 165.0)
    assert not ok
    assert any("exceeds scope max_spend_usd" in e for e in errs)


def test_ab_tests_and_video_segments():
    ab = get_ab_tests("case_01", "2026-06-05")
    assert len(ab) == 1
    assert ab[0]["comparison_id"] == "ab-test_01"
    vs = get_video_segments("case_01", "2026-06-05")
    assert len(vs) >= 2
