"""VLM pre-inspection and caching for all image (.jpg) and video (.mp4) creative assets."""

from __future__ import annotations

import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List

from google import genai
from google.genai import types

from config import (
    CACHE_DIR,
    DATASET_DIR,
    EVAL_DIR,
    GEMINI_API_KEY,
    GEMINI_VLM_MODEL,
    GLOBAL_RATE_LIMITER,
    GLOBAL_USAGE,
    parse_retry_delay,
)

IMAGE_PROMPT = (
    "Inspect this marketing ad image carefully. Return a concise JSON object with keys:\n"
    "- summary: 1-2 sentence description of the main subject, setting, and composition.\n"
    "- item_counts: notable counts of objects/products/people (e.g., '1 cup', '2 phones').\n"
    "- on_screen_text: exact visible text, prices, offers, or CTA buttons in the image.\n"
    "- visual_details: colors, framing, background, and any product/offer details relevant to A/B testing."
)

VIDEO_PROMPT = (
    "Inspect this marketing ad video carefully with timestamps from 00:00. Return a concise JSON object with keys:\n"
    "- summary: 1-2 sentence overview of the video ad.\n"
    "- opening_shot: what appears in the first 00:00-00:03.\n"
    "- scenes: list of {timestamp: 'MM:SS-MM:SS', visual: '...', on_screen_text: '...', audio: '...'} for each distinct scene/beat.\n"
    "- product_demo_timestamp: timestamp range where the product/app/CTA is clearly shown, or null.\n"
    "- key_details: any offers, prices, or visual hooks relevant to creative testing."
)


def _call_with_retry(fn, max_retries: int = 6):
    delay = 5.0
    for attempt in range(max_retries):
        GLOBAL_RATE_LIMITER.wait()
        try:
            return fn()
        except Exception as e:
            msg = str(e)
            if attempt == max_retries - 1:
                raise
            if "429" in msg or "RESOURCE_EXHAUSTED" in msg or "503" in msg or "500" in msg:
                wait_s = parse_retry_delay(msg, default=delay)
                time.sleep(wait_s)
                delay = min(delay * 2, 45.0)
            else:
                raise


def inspect_single_media(client: genai.Client, media_rel: str) -> Dict[str, Any]:
    full_path = DATASET_DIR / media_rel
    if not full_path.exists():
        return {"error": f"Missing file: {media_rel}"}

    ext = full_path.suffix.lower()
    if ext in {".jpg", ".jpeg", ".png", ".webp"}:
        mime = "image/jpeg" if ext in {".jpg", ".jpeg"} else f"image/{ext[1:]}"
        data = full_path.read_bytes()

        def _run_img():
            return client.models.generate_content(
                model=GEMINI_VLM_MODEL,
                contents=[
                    types.Part.from_bytes(data=data, mime_type=mime),
                    IMAGE_PROMPT,
                ],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.1,
                ),
            )

        resp = _call_with_retry(_run_img)
    elif ext == ".mp4":
        size_mb = full_path.stat().st_size / (1024 * 1024)
        if size_mb < 15.0:
            data = full_path.read_bytes()

            def _run_vid_inline():
                return client.models.generate_content(
                    model=GEMINI_VLM_MODEL,
                    contents=[
                        types.Part.from_bytes(data=data, mime_type="video/mp4"),
                        VIDEO_PROMPT,
                    ],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.1,
                    ),
                )

            resp = _call_with_retry(_run_vid_inline)
        else:
            uploaded = client.files.upload(file=str(full_path))
            while uploaded.state.name == "PROCESSING":
                time.sleep(2)
                uploaded = client.files.get(name=uploaded.name)
            try:
                def _run_vid_file():
                    return client.models.generate_content(
                        model=GEMINI_VLM_MODEL,
                        contents=[uploaded, VIDEO_PROMPT],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            temperature=0.1,
                        ),
                    )

                resp = _call_with_retry(_run_vid_file)
            finally:
                try:
                    client.files.delete(name=uploaded.name)
                except Exception:
                    pass
    else:
        return {"error": f"Unsupported extension: {ext}"}

    um = resp.usage_metadata
    if um:
        GLOBAL_USAGE.record(
            provider="google",
            model=GEMINI_VLM_MODEL,
            stage="media_vlm",
            input_tokens=um.prompt_token_count or 0,
            output_tokens=um.candidates_token_count or 0,
            cached_tokens=getattr(um, "cached_content_token_count", 0) or 0,
        )

    text = (resp.text or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"raw_text": text}


def build_media_cache(max_workers: int = 4) -> Dict[str, Any]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / "media_descriptions.json"
    usage_file = EVAL_DIR / "usage_stats.json"
    GLOBAL_USAGE.load_and_merge(usage_file)

    if cache_file.exists():
        cache = json.loads(cache_file.read_text(encoding="utf-8"))
    else:
        cache = {}

    conn = sqlite3.connect(str(DATASET_DIR / "ads.sqlite"))
    media_paths: List[str] = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT media_path FROM ads WHERE media_path IS NOT NULL AND media_path != '' ORDER BY media_path"
        ).fetchall()
    ]
    conn.close()

    todo = [m for m in media_paths if m not in cache]
    print(f"Total media assets: {len(media_paths)}, cached: {len(cache)}, todo: {len(todo)}")
    if not todo:
        return cache

    client = genai.Client(api_key=GEMINI_API_KEY)
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(inspect_single_media, client, m): m for m in todo}
        done_count = 0
        for fut in as_completed(futures):
            m = futures[fut]
            try:
                cache[m] = fut.result()
                done_count += 1
                if done_count % 10 == 0 or done_count == len(todo):
                    cache_file.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
                    GLOBAL_USAGE.save(usage_file)
                    print(f"  Cached {done_count}/{len(todo)} media assets...")
            except Exception as e:
                print(f"  ERROR inspecting {m}: {e}")

    cache_file.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
    GLOBAL_USAGE.save(usage_file)
    return cache


if __name__ == "__main__":
    build_media_cache(max_workers=4)
