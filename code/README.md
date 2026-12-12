# Are the Campaigns Working? — Campaign Allocation Agent & Evaluator

## Overview

This solution implements an AI-powered marketing campaign allocation agent and end-to-end evaluator for the HackerRank Orchestrate December 2026 challenge.

### Architecture
- **`code/config.py`**: Loads configuration from `.env`, manages Gemini model selection (`gemini-3.5-flash-lite` by default), sliding-window rate limiting (`GEMINI_RPM`), and thread-safe token/cost tracking (`UsageTracker`).
- **`code/tools.py`**: Structured retrieval and computation tools:
  - `get_campaign_brief`: Reads campaign briefs from `dataset/campaign_briefs/`.
  - `get_case_scopes`: Retrieves markets, audiences, placements, eligibility, and spend caps from `case_scopes.sqlite`.
  - `query_performance`: Joins `delivery_report`, `outcome_reports`, `secondary_reports`, and `ad_limits` strictly filtered by `as_of` cutoff (`delivery_date <= as_of`, `reported_on <= as_of`), computing primary metrics (`cost_per_outcome`, `max_confirmed_outcomes`, `net_value`) and secondary limit checks (`<=`, `>=`).
  - `get_ad_details`: Retrieves campaign and peer ad copy, CTAs, and media paths from `ads.sqlite`.
  - `get_ab_tests`: Retrieves completed A/B comparisons (`ab_tests.sqlite`) visible at `as_of`.
  - `get_video_segments`: Retrieves timestamped video segment engagement (`video_segment_metrics.sqlite`) with CTA click rates per 100 playbacks.
  - `inspect_creative_media`: Returns VLM-analyzed visual/audio/timestamped details for `.jpg` and `.mp4` assets.
- **`code/media_cache.py`**: Multimodal VLM pre-inspection pipeline using Gemini to analyze all 80 unique `.jpg` and `.mp4` creative assets into `code/cache/media_descriptions.json`.
- **`code/agent.py`** & **`code/prompts.py`**: Gemini tool-calling and structured-JSON campaign strategist with deterministic verification (`verify_allocations`) and automatic self-correction retries if any budget, scope cap, ad limit, eligibility, or secondary-limit rule is violated.
- **`code/main.py`**: Batch runner with checkpointing (`--resume`), usage tracking (`evaluation/usage_report.md`), and UTF-8 LF CSV output (`output.csv`).
- **`code/evaluation/main.py`**: End-to-end evaluator checking Evidence (citations, `as_of` cutoff), Reasoning (exact metric reconciliation, A/B test coverage, rationale), and Decision (eligibility, budget, caps, secondary limits), outputting one verdict per `case_id` in `evaluation/evaluation.md`.

## Setup

1. Install Python 3.10+ dependencies:
   ```bash
   pip install -r code/requirements.txt
   ```
2. Set your Gemini API key in `.env` at the repository root:
   ```env
   GEMINI_API_KEY=your_api_key_here
   GEMINI_RPM=14
   ```

## Reproduce `output.csv` and Evaluation Reports

1. (Optional, already cached in `code/cache/media_descriptions.json`) Inspect media assets with VLM:
   ```bash
   python code/media_cache.py
   ```
2. Generate `output.csv` for all 500 scored requests:
   ```bash
   python code/main.py --reset-usage --workers 2
   ```
   *(If interrupted, resume with `python code/main.py --resume --workers 2`.)*
3. Run the evaluator on the full scored run:
   ```bash
   python code/evaluation/main.py
   ```

## Reproducibility & Nondeterminism
- Deterministic SQLite queries at `as_of` guarantee exact `decision_metrics_json` values, eligibility filtering, and budget/cap reconciliation.
- LLM temperature is set to `0.1` for consistent reasoning; minor phrasing variations in `rationale`, `creative_recommendations_json`, and `comparisons_json` can occur across runs.
