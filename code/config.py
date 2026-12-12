"""Configuration, model settings, and thread-safe token/cost tracking."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
CODE_DIR = Path(__file__).resolve().parent
DATASET_DIR = Path(os.getenv("DATASET_DIR", str(REPO_ROOT / "dataset")))
CACHE_DIR = CODE_DIR / "cache"
EVAL_DIR = CODE_DIR / "evaluation"
TRACES_DIR = EVAL_DIR / "traces"

load_dotenv(REPO_ROOT / ".env")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_VLM_MODEL = os.getenv("GEMINI_VLM_MODEL", "gemini-3.5-flash-lite")
GEMINI_EVAL_MODEL = os.getenv("GEMINI_EVAL_MODEL", "gemini-3.5-flash-lite")

# Approximate USD per 1M tokens for Gemini models (update if pricing changes)
MODEL_PRICING_PER_1M: Dict[str, Dict[str, float]] = {
    "gemini-3.5-flash-lite": {"input": 0.075, "output": 0.30},
    "gemini-3.5-flash": {"input": 0.15, "output": 0.60},
    "gemini-3.1-flash-lite": {"input": 0.075, "output": 0.30},
    "gemini-3.6-flash": {"input": 0.15, "output": 0.60},
    "gemini-2.5-flash": {"input": 0.15, "output": 0.60},
    "gemini-2.5-flash-lite": {"input": 0.075, "output": 0.30},
    "gemini-2.5-pro": {"input": 1.25, "output": 10.00},
}

MODEL_FALLBACK_ORDER = list(
    dict.fromkeys([GEMINI_MODEL, "gemini-3.5-flash", "gemini-3.1-flash-lite", "gemini-3.6-flash"])
)


@dataclass
class StageUsage:
    provider: str
    model: str
    stage: str
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0

    def estimated_cost_usd(self) -> float:
        prices = MODEL_PRICING_PER_1M.get(self.model, {"input": 0.15, "output": 0.60})
        return (
            (self.input_tokens / 1_000_000.0) * prices["input"]
            + (self.output_tokens / 1_000_000.0) * prices["output"]
        )


class UsageTracker:
    """Thread-safe accumulator for LLM/VLM calls, tokens, and estimated costs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stats: Dict[str, StageUsage] = {}

    def record(
        self,
        *,
        provider: str,
        model: str,
        stage: str,
        input_tokens: int,
        output_tokens: int,
        cached_tokens: int = 0,
    ) -> None:
        key = f"{provider}::{model}::{stage}"
        with self._lock:
            if key not in self._stats:
                self._stats[key] = StageUsage(provider=provider, model=model, stage=stage)
            entry = self._stats[key]
            entry.calls += 1
            entry.input_tokens += int(input_tokens or 0)
            entry.output_tokens += int(output_tokens or 0)
            entry.cached_tokens += int(cached_tokens or 0)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            items = [asdict(v) for v in self._stats.values()]
            for item, obj in zip(items, self._stats.values()):
                item["estimated_cost_usd"] = round(obj.estimated_cost_usd(), 6)
            return {"entries": items}

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.snapshot(), indent=2), encoding="utf-8")

    def load_and_merge(self, path: Path) -> None:
        if not path.exists():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        with self._lock:
            for item in data.get("entries", []):
                key = f"{item['provider']}::{item['model']}::{item['stage']}"
                self._stats[key] = StageUsage(
                    provider=item["provider"],
                    model=item["model"],
                    stage=item["stage"],
                    calls=item.get("calls", 0),
                    input_tokens=item.get("input_tokens", 0),
                    output_tokens=item.get("output_tokens", 0),
                    cached_tokens=item.get("cached_tokens", 0),
                )


GLOBAL_USAGE = UsageTracker()


class RateLimiter:
    """Thread-safe sliding-window rate limiter (requests per minute)."""

    def __init__(self, rpm: int = 14) -> None:
        self.rpm = rpm
        self._lock = threading.Lock()
        self._timestamps: deque[float] = deque()

    def wait(self) -> None:
        if self.rpm <= 0:
            return
        while True:
            with self._lock:
                now = time.monotonic()
                while self._timestamps and now - self._timestamps[0] >= 60.5:
                    self._timestamps.popleft()
                if len(self._timestamps) < self.rpm:
                    self._timestamps.append(now)
                    return
                sleep_for = 60.5 - (now - self._timestamps[0])
            time.sleep(max(0.1, sleep_for))


RPM_LIMIT = int(os.getenv("GEMINI_RPM", "14"))
GLOBAL_RATE_LIMITER = RateLimiter(rpm=RPM_LIMIT)


def parse_retry_delay(err_msg: str, default: float = 15.0, max_delay: float = 60.0) -> float:
    m = re.search(r"retryDelay['\"]?:\s*['\"]?(\d+(?:\.\d+)?)s", err_msg)
    if m:
        return min(float(m.group(1)) + 1.0, max_delay)
    m2 = re.search(r"retry in (\d+(?:\.\d+)?)s", err_msg, re.IGNORECASE)
    if m2:
        return min(float(m2.group(1)) + 1.0, max_delay)
    return min(default, max_delay)
