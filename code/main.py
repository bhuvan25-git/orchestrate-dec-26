"""Main entry point to run the Campaign Allocation Agent over marketing requests and generate output.csv."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List

CODE_DIR = Path(__file__).resolve().parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from google import genai
from google.genai import types

from agent import run_case
from config import (
    DATASET_DIR,
    EVAL_DIR,
    GEMINI_API_KEY,
    GLOBAL_USAGE,
    REPO_ROOT,
)

OUTPUT_COLUMNS = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]


def write_usage_report(num_requests: int, report_path: Path) -> None:
    snap = GLOBAL_USAGE.snapshot()
    entries = snap.get("entries", [])
    total_calls = sum(e["calls"] for e in entries)
    total_in = sum(e["input_tokens"] for e in entries)
    total_out = sum(e["output_tokens"] for e in entries)
    total_tokens = total_in + total_out
    total_cost = sum(e["estimated_cost_usd"] for e in entries)
    avg_tokens = (total_tokens / num_requests) if num_requests else 0.0
    avg_cost = (total_cost / num_requests) if num_requests else 0.0

    lines = [
        "# Token Usage and Cost Analysis",
        "",
        f"- **Scored Requests Processed:** {num_requests}",
        f"- **Total Model Calls:** {total_calls}",
        f"- **Total Input Tokens:** {total_in:,}",
        f"- **Total Output Tokens:** {total_out:,}",
        f"- **Total Tokens:** {total_tokens:,}",
        f"- **Average Tokens per Request:** {avg_tokens:,.1f}",
        f"- **Estimated Total Cost (USD):** ${total_cost:.4f}",
        f"- **Estimated Cost per Request (USD):** ${avg_cost:.6f}",
        "",
        "## Per-Model & Stage Breakdown",
        "",
        "| Provider | Model | Stage | Calls | Input Tokens | Output Tokens | Total Tokens | Est. Cost (USD) |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for e in entries:
        t_tok = e["input_tokens"] + e["output_tokens"]
        lines.append(
            f"| {e['provider']} | {e['model']} | {e['stage']} | {e['calls']} | "
            f"{e['input_tokens']:,} | {e['output_tokens']:,} | {t_tok:,} | ${e['estimated_cost_usd']:.4f} |"
        )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Campaign Allocation Agent")
    parser.add_argument(
        "--input",
        type=Path,
        default=DATASET_DIR / "marketing_requests.csv",
        help="Path to input requests CSV",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "output.csv",
        help="Path to output CSV",
    )
    parser.add_argument("--limit", type=int, default=None, help="Limit number of rows")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent workers")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from existing output CSV if present",
    )
    parser.add_argument(
        "--reset-usage",
        action="store_true",
        help="Reset usage_stats.json before running",
    )
    args = parser.parse_args()

    usage_file = EVAL_DIR / "usage_stats.json"
    if args.reset_usage and usage_file.exists():
        usage_file.unlink()
    GLOBAL_USAGE.load_and_merge(usage_file)

    with args.input.open("r", encoding="utf-8") as f:
        requests = list(csv.DictReader(f))

    if args.limit is not None:
        requests = requests[: args.limit]

    existing_rows: Dict[str, Dict[str, str]] = {}
    if args.resume and args.output.exists():
        with args.output.open("r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                existing_rows[r["case_id"]] = r

    todo = [r for r in requests if r["case_id"] not in existing_rows]
    print(f"Total requests: {len(requests)}, already done: {len(existing_rows)}, todo: {len(todo)}")

    client = genai.Client(api_key=GEMINI_API_KEY, http_options=types.HttpOptions(timeout=60000))
    results_map: Dict[str, Dict[str, str]] = dict(existing_rows)

    if todo:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(run_case, r, client, True): r["case_id"] for r in todo}
            completed = 0
            for fut in as_completed(futures):
                cid = futures[fut]
                try:
                    results_map[cid] = fut.result()
                except Exception as e:
                    print(f"ERROR on {cid}: {e}")
                    raise
                completed += 1
                if completed % 10 == 0 or completed == len(todo):
                    print(f"Processed {completed}/{len(todo)} requests...")
                    GLOBAL_USAGE.save(usage_file)
                    # Incremental checkpoint write
                    ordered = [results_map[r["case_id"]] for r in requests if r["case_id"] in results_map]
                    _write_csv(args.output, ordered)

    ordered_final = [results_map[r["case_id"]] for r in requests]
    _write_csv(args.output, ordered_final)
    GLOBAL_USAGE.save(usage_file)
    write_usage_report(len(requests), EVAL_DIR / "usage_report.md")
    print(f"Wrote {len(ordered_final)} rows to {args.output}")


def _write_csv(path: Path, rows: List[Dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=OUTPUT_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in OUTPUT_COLUMNS})


if __name__ == "__main__":
    main()
