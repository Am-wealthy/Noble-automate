#!/usr/bin/env python3
"""Direct YouTube Automation Pipeline (No Modal required).

Runs cleanly on GitHub Actions (free Ubuntu runner) or locally.

Formats:
  - `--format short` (Visual Top-5 Countdown Short with Kokoro ONNX voiceover):
      1. Bold intro title card (e.g., "5 MOST EXPENSIVE PLACES IN THE WORLD")
      2. 5 HD visual cards (#5 -> #1) — ALL video sources checked FIRST
         (NASA -> Wikimedia -> Pixabay -> Pexels), falling back to smoothly
         animated high-res images (Ken Burns zoom) when no video exists.
      3. Item rank, bold name, and short educational fact fade in slowly.
      4. Final card: "FOLLOW FOR MORE".
      5. Audio: studio-mastered Kokoro ONNX voiceover per card + one continuous
         background music track (-24 dB, gently sidechain-ducked under speech)
         + subtle Wikimedia Commons SFX at each reveal (zero post-outro SFX).
  - `--format long` (Narrated Long-Form Documentary, 16:9):
      Strict scripting rules + resilient never-stopping voiceover via
      `voiceover_guard.py` + videos-first media + Thumbnail Idea overlay.

Usage:
    python pipelines/auto_youtube.py --format short --skip-upload
    python pipelines/auto_youtube.py --format short --topic "5 Most Beautiful Animals on Earth" --bgm 2
    python pipelines/auto_youtube.py --format long --topic "How Jet Engines Work"
    python pipelines/auto_youtube.py --format short --dry-run
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import secrets
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from open_media_fetcher import fetch_best_sfx, fetch_best_visual_media  # noqa: E402
from voiceover_guard import (  # noqa: E402
    DEFAULT_KOKORO_SPEED,
    DEFAULT_KOKORO_VOICE,
    NORMAL_PAUSE_MS,
    REVEAL_PAUSE_MS,
    apply_studio_vocal_chain,
    build_weighted_caption_cues,
    clamp_cues_to_audio_duration,
    clamp_pause_ms,
    concat_beats_with_pauses,
    normalize_voice_and_speed,
    probe_stream_duration,
    synthesize_beat_voiceover,
    verify_audio_matches_video,
)

STARTER_TOPICS_SHORT = (
    "5 Most Beautiful Currencies in the World",
)

STARTER_TOPICS_LONG = (
    "The Most Beautiful Currencies in the World and the Stories Behind Them",
)

DEFAULT_TOPICS_SHORT = (
    "5 Most Beautiful Currencies in the World",
    "5 Most Beautiful Animals on Earth",
    "5 Most Beautiful Tribes and Traditional Cultures in the World",
    "5 Most Beautiful Birds on the Planet",
    "5 Most Beautiful Places in the World",
    "5 Most Beautiful Flowers Ever Discovered",
    "5 Most Beautiful Wild Horses in the World",
    "5 Most Beautiful Butterflies on Earth",
    "5 Most Beautiful Gemstones Found in Nature",
    "5 Most Beautiful Islands You Can Actually Visit",
    "5 Most Beautiful Waterfalls on the Planet",
    "5 Most Beautiful Traditional Outfits Around the World",
    "5 Most Beautiful Castles Still Standing Today",
    "5 Most Beautiful Villages Hidden in the Mountains",
    "5 Most Beautiful Mosques Ever Built",
    "5 Most Beautiful Libraries in the World",
    "5 Most Beautiful Lakes That Look Unreal",
    "5 Most Beautiful Beaches With Crystal Water",
    "5 Most Beautiful Cathedrals on Earth",
    "5 Most Beautiful Forests on the Planet",
    "5 Most Beautiful Fish in the Ocean",
    "5 Most Beautiful Gardens in the World",
    "5 Most Beautiful Big Cats Alive Today",
    "5 Most Beautiful Palaces Still Standing",
    "5 Most Beautiful Coral Reefs on Earth",
)

DEFAULT_TOPICS_LONG = (
    "The Most Beautiful Currencies in the World and the Stories Behind Them",
    "The Most Beautiful Animals on Earth and What Makes Them Extraordinary",
    "The Most Beautiful Tribes and Living Cultural Traditions Around the World",
    "The Most Beautiful Places on Earth That Look Almost Unreal",
    "The Most Beautiful Birds in Nature and Their Incredible Plumage",
    "The Most Beautiful Flowers and Gardens Around the World",
    "The Most Beautiful Castles and Palaces Ever Built",
    "The Most Beautiful Islands and Turquoise Beaches on the Planet",
    "The Most Beautiful Gemstones and Crystals Formed by Nature",
    "The Most Beautiful Traditional Attire and Art Forms Across Cultures",
    "The Most Beautiful Mountain Villages and Hidden Landscapes on Earth",
    "The Most Beautiful Waterfalls and Lakes Across Every Continent",
    "The Most Beautiful Historic Libraries and Cathedrals in the World",
)

THUMBNAILS_DIR = REPO_ROOT / "public" / "assets" / "thumbnails"
THUMBNAIL_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")

# Exact 4 user-uploaded background music tracks for Shorts
SHORT_BGM_TRACKS = (
    {
        "id": "1",
        "path": REPO_ROOT / "public" / "assets" / "aistudio" / "sub_clair-music-background-631831_97cf04e9.mp3",
        "label": "Upbeat Warm Groove (currencies, places, tribes, cultures, luxury, travel, villages)",
        "keywords": ("currency", "currencies", "banknote", "banknotes", "money", "coin", "coins", "expensive", "luxury", "rich", "billion", "city", "cities", "place", "places", "island", "house", "hotel", "travel", "gold", "country", "countries", "tribe", "tribes", "culture", "cultural", "outfit", "outfits", "dress", "attire", "village", "villages"),
    },
    {
        "id": "2",
        "path": REPO_ROOT / "public" / "assets" / "aistudio" / "alex-morgan-background-music-545525_4eb9fcfd.mp3",
        "label": "Uplifting Acoustic Nature (animals, birds, flowers, oceans, wonders)",
        "keywords": ("beautiful", "animal", "animals", "bird", "birds", "ocean", "sea", "nature", "forest", "forests", "wonder", "wonders", "colorful", "wildlife", "reef", "reefs", "tree", "waterfall", "waterfalls", "flower", "flowers", "garden", "gardens", "butterfly", "butterflies", "horse", "horses", "lake", "lakes", "beach", "beaches", "fish", "cat", "cats"),
    },
    {
        "id": "3",
        "path": REPO_ROOT / "public" / "assets" / "aistudio" / "arpmedia-piano-background-music-577850_44cd9d48.mp3",
        "label": "Emotional Minimalist Piano (rare, peaceful, hidden, historic beauty)",
        "keywords": ("rare", "rarest", "endangered", "extinct", "small in number", "disappearing", "almost gone", "last", "fewest", "abandoned", "mystery", "ruins", "deepest", "hidden", "historic"),
    },
    {
        "id": "4",
        "path": REPO_ROOT / "public" / "assets" / "aistudio" / "nastelbom-background-music-617066_4cfc10ed.mp3",
        "label": "Modern Clean Plucks (castles, palaces, gemstones, architecture, art)",
        "keywords": ("fast", "fastest", "largest", "biggest", "tallest", "space", "planet", "mega", "building", "science", "tech", "fact", "record", "bridge", "telescope", "volcano", "castle", "castles", "palace", "palaces", "gem", "gems", "gemstone", "gemstones", "crystal", "mosque", "mosques", "library", "libraries", "cathedral", "cathedrals"),
    },
)

DEFAULT_VOICE = DEFAULT_KOKORO_VOICE
DEFAULT_SPEED = DEFAULT_KOKORO_SPEED
LONGFORM_BGM_DB = -24  # subtle bed strictly inside -22 dB to -26 dB with gentle speech ducking
FPS = 30
XFADE_COMP_SEC = 0.0  # concat pipeline keeps exact scene-locked audio duration

LISTICLE_INTRO_SEC = 2.4        # clean opening topic banner
LISTICLE_NAME_CARD_SEC = 1.8    # pure black screen showing only the place rank & name before its visual
LISTICLE_INFO_HIDE_SEC = 3.5    # brief info text on the video/image disappears at exactly 3.5 seconds
LISTICLE_ITEM_SEC = 5.5         # 3.5s info text + 2.0s completely clean unobstructed visual
LISTICLE_OUTRO_SEC = 2.2        # clean black closing CTA card (zero collision, zero post-outro SFX)
VIEW_HOLD_AFTER_VOICE_SEC = 2.0 # clean text-free visual hold
SHORT_VOICE_LEAD_PAD_SEC = 0.12 # reserved for long-form / voice helpers
VALID_SUBJECT_TYPES = ("real_photo", "drone", "macro", "diagram", "map")
DEFAULT_VISUAL_FORBIDDEN_TERMS = (
    "watercolor",
    "sketch",
    "drawing",
    "cartoon",
    "illustration",
    "costume",
    "cosplay",
    "green screen",
    "chroma key",
    "stock metaphor",
    "clipart",
    "vector",
    "anime",
    "abstract background",
    "solid background",
    "red background",
    "studio backdrop",
    "wallpaper",
    "gradient",
    "flag",
)
DANGLING_END_WORDS = {
    "often", "of", "which", "and", "the", "a", "an", "in", "on", "at", "to", "for",
    "with", "from", "by", "as", "or", "but", "yet", "so", "if", "when", "where",
    "who", "that", "this", "these", "those", "them", "their", "its", "is", "are",
    "was", "were", "be", "been", "being", "have", "has", "had", "into", "onto",
    "about", "because", "while", "until", "than", "then", "very", "just", "also",
    "like", "near", "over", "under", "between", "through", "during", "made",
}
MAX_TOPIC_ATTEMPTS = 5     # restart fresh with a new topic if any item lacks exact video/image
MAX_SHORT_WALL_SEC = 420.0 # 7-minute hard fetch/retry budget so GitHub Actions never hangs 45m
DEFAULT_HISTORY_PATH = REPO_ROOT / "output_history" / "history.json"


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def _format_timestamp(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    m, sec = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h > 0 else f"{m:02d}:{sec:02d}"


def _format_ass_time(seconds: float) -> str:
    cs_total = max(0, int(round(seconds * 100)))
    h, rem = divmod(cs_total, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().replace("\\", "").replace("{", "(").replace("}", ")")


def _normalize_hashtags(raw: Any, topic: str) -> list[str]:
    tags: list[str] = []
    if isinstance(raw, list):
        for t in raw:
            clean = "#" + re.sub(r"[^A-Za-z0-9_]", "", str(t or ""))
            if len(clean) > 2 and clean.lower() not in {x.lower() for x in tags}:
                tags.append(clean)
    if len(tags) < 3:
        words = [w for w in re.findall(r"[A-Za-z0-9]+", topic) if len(w) > 3]
        for w in words:
            tag = "#" + w.capitalize()
            if tag.lower() not in {x.lower() for x in tags}:
                tags.append(tag)
            if len(tags) >= 4:
                break
    while len(tags) < 3:
        tags.append(("#Science", "#Explained", "#Engineering")[len(tags)])
    return tags[:5]


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("Script JSON must be an object.")
    return data


def _load_history(history_path: Path) -> dict[str, Any]:
    if history_path and history_path.is_file():
        try:
            raw = json.loads(history_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {
                    "used_topics": [str(x) for x in raw.get("used_topics", []) if x],
                    "used_titles": [str(x) for x in raw.get("used_titles", []) if x],
                    "used_items": [str(x) for x in raw.get("used_items", []) if x],
                    "used_urls": [str(x) for x in raw.get("used_urls", []) if x],
                    "used_thumbnails": [str(x) for x in raw.get("used_thumbnails", []) if x],
                    "top_topics": [str(x) for x in raw.get("top_topics", []) if x],
                    "last_bgm_id": str(raw.get("last_bgm_id", "")),
                }
        except Exception:
            pass
    return {
        "used_topics": [],
        "used_titles": [],
        "used_items": [],
        "used_urls": [],
        "used_thumbnails": [],
        "top_topics": [],
        "last_bgm_id": "",
    }


def _save_history(history_path: Path, history: dict[str, Any]) -> None:
    if not history_path:
        return
    try:
        history_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "used_topics": history.get("used_topics", [])[-120:],
            "used_titles": history.get("used_titles", [])[-120:],
            "used_items": history.get("used_items", [])[-250:],
            "used_urls": history.get("used_urls", [])[-300:],
            "used_thumbnails": history.get("used_thumbnails", [])[-1000:],
            "top_topics": history.get("top_topics", [])[-30:],
            "last_bgm_id": str(history.get("last_bgm_id", "")),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        history_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception as exc:
        log(f"  [history] could not save history: {exc}")


def _sha256_short(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _pick_next_unused_thumbnail(history: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    """Pick ONE unused raw thumbnail image from public/assets/thumbnails/ without editing or adding text.

    Tracks both filename and SHA-256 hash in history['used_thumbnails'] so images are NEVER reused.
    Returns metadata describing status ('ready' | 'exhausted'), copied output path, keys to record, and remaining count.
    """
    import shutil

    THUMBNAILS_DIR.mkdir(parents=True, exist_ok=True)
    used_set = {str(x).strip().lower() for x in history.get("used_thumbnails", []) if x}
    candidates = sorted(
        [
            p
            for p in THUMBNAILS_DIR.iterdir()
            if p.is_file() and p.suffix.lower() in THUMBNAIL_EXTENSIONS and not p.name.startswith(".")
        ],
        key=lambda p: p.name.lower(),
    )

    unused: list[tuple[Path, str, str]] = []
    for p in candidates:
        name_key = f"name:{p.name.lower()}"
        hash_key = f"sha256:{_sha256_short(p)}"
        if name_key not in used_set and hash_key not in used_set:
            unused.append((p, name_key, hash_key))

    status_file = out_dir / "thumbnail_status.txt"
    if not unused:
        msg = (
            "No unused thumbnail images left in public/assets/thumbnails/! "
            "Please upload more images so future videos get custom thumbnails (no images will be reused or edited)."
        )
        log(f"::warning::{msg}")
        out_dir.mkdir(parents=True, exist_ok=True)
        status_file.write_text(f"STATUS: EXHAUSTED\nREMAINING: 0\nMESSAGE: {msg}\n", encoding="utf-8")
        return {
            "status": "exhausted",
            "source_path": None,
            "output_path": None,
            "record_keys": [],
            "remaining_after": 0,
            "message": msg,
        }

    chosen_path, name_key, hash_key = unused[0]
    remaining_after = len(unused) - 1
    out_dir.mkdir(parents=True, exist_ok=True)
    dest_path = out_dir / f"thumbnail{chosen_path.suffix.lower()}"
    # Copy byte-for-byte — NEVER edit, crop, resize, or write text onto user-supplied thumbnails!
    shutil.copy2(chosen_path, dest_path)

    size_mb = dest_path.stat().st_size / (1024 * 1024)
    note = ""
    if size_mb > 2.0:
        note = f" (note: {size_mb:.2f} MB exceeds YouTube's 2 MB API thumbnail limit; kept untouched)"
        log(f"::warning::Thumbnail '{chosen_path.name}' is {size_mb:.2f} MB (over YouTube's 2 MB API limit). Keeping it completely unedited.")

    if remaining_after == 0:
        warn = (
            f"Used the LAST unused thumbnail image ('{chosen_path.name}'). "
            "Please send/upload more thumbnail images before the next video runs!"
        )
        log(f"::warning::{warn}")
        status_file.write_text(
            f"STATUS: LAST_USED\nUSED: {chosen_path.name}\nREMAINING: 0\nMESSAGE: {warn}\n",
            encoding="utf-8",
        )
    elif remaining_after <= 2:
        warn = f"Using raw thumbnail '{chosen_path.name}'{note}. Low queue: only {remaining_after} unused image(s) left — send more soon!"
        log(f"::warning::{warn}")
        status_file.write_text(
            f"STATUS: LOW\nUSED: {chosen_path.name}\nREMAINING: {remaining_after}\nMESSAGE: {warn}\n",
            encoding="utf-8",
        )
    else:
        log(f"  [thumbnail] using raw unedited '{chosen_path.name}'{note} ({remaining_after} unused left)")
        status_file.write_text(
            f"STATUS: OK\nUSED: {chosen_path.name}\nREMAINING: {remaining_after}\nMESSAGE: Raw image copied untouched.\n",
            encoding="utf-8",
        )

    return {
        "status": "ready",
        "source_path": chosen_path,
        "output_path": dest_path,
        "record_keys": [name_key, hash_key],
        "remaining_after": remaining_after,
        "message": f"Used raw image '{chosen_path.name}' ({remaining_after} left)",
    }


def _gemini_models() -> tuple[str, ...]:
    env_model = os.getenv("GEMINI_MODEL", "").strip()
    return tuple(
        dict.fromkeys(
            [m for m in (env_model, "gemini-helium", "gemini-3.5-flash-lite", "gemini-4-hydrogen") if m]
        )
    )


def _is_missing_model_error(exc: Exception) -> bool:
    s = str(exc).lower()
    return any(
        tok in s
        for tok in ("404", "not_found", "no longer available", "not found", "unsupported model", "is not supported")
    )


def _is_transient_gemini_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    s = str(exc).lower()
    return any(
        tok in s
        for tok in (
            "503",
            "unavailable",
            "high demand",
            "overloaded",
            "429",
            "resource_exhausted",
            "rate limit",
            "500",
            "internal",
            "502",
            "504",
            "deadline_exceeded",
            "temporarily",
            "try again later",
            "connection reset",
            "remotedisconnected",
            "timed out",
        )
    )


def _build_fast_json_config(types: Any, *, max_output_tokens: int = 1600) -> tuple[Any, Any]:
    """Return (preferred_fast_cfg, plain_fallback_cfg) for fast structured JSON generation."""
    plain = types.GenerateContentConfig(
        response_mime_type="application/json",
        max_output_tokens=max_output_tokens,
    )
    try:
        thinking_level = None
        tl_enum = getattr(types, "ThinkingLevel", None)
        if tl_enum is not None:
            thinking_level = getattr(tl_enum, "MINIMAL", None) or getattr(tl_enum, "LOW", None)
        if thinking_level is not None and hasattr(types, "ThinkingConfig"):
            fast = types.GenerateContentConfig(
                response_mime_type="application/json",
                max_output_tokens=max_output_tokens,
                thinking_config=types.ThinkingConfig(thinking_level=thinking_level),
            )
            return fast, plain
    except Exception:
        pass
    return plain, plain


def _generate_json_with_resilience(
    client: Any,
    prompt: str,
    *,
    label: str,
    timeout_sec: float = 75.0,
    min_call_timeout_sec: float = 20.0,
    max_rounds: int = 3,
    wall_budget_sec: float = 300.0,
    preferred_model: str | None = None,
    validate_fn: Any = None,
    max_output_tokens: int = 1600,
) -> tuple[Any, str]:
    """Call Gemini JSON generation across healthy models with bounded exponential backoff on 503/429 spikes."""
    from google.genai import types

    models = list(
        dict.fromkeys([m for m in (preferred_model, *_gemini_models()) if m])
    )
    dead_models: set[str] = set()
    no_thinking_models: set[str] = set()
    errors: list[str] = []
    started = time.monotonic()
    fast_cfg, plain_cfg = _build_fast_json_config(types, max_output_tokens=max_output_tokens)
    budget_exhausted = False

    for round_idx in range(1, max_rounds + 1):
        live_models = [m for m in models if m not in dead_models]
        if not live_models or budget_exhausted:
            break
        round_had_transient = False

        for model_idx, model_name in enumerate(live_models):
            # Retry once immediately on malformed JSON/validation error, NOT on 503/timeout (rotate immediately).
            for parse_try in range(1, 3):
                remaining = wall_budget_sec - (time.monotonic() - started)
                if remaining < min_call_timeout_sec:
                    log(
                        f"  [{label}] stopping before {model_name} (r{round_idx}): "
                        f"only {max(0.0, remaining):.0f}s left in {wall_budget_sec:.0f}s budget"
                    )
                    budget_exhausted = True
                    break
                call_timeout = min(timeout_sec, remaining)
                use_cfg = plain_cfg if model_name in no_thinking_models else fast_cfg
                try:
                    resp = _generate_content_with_timeout(
                        client,
                        model_name,
                        prompt,
                        use_cfg,
                        timeout_sec=call_timeout,
                        label=f"{label}:r{round_idx}" if parse_try == 1 else f"{label}:r{round_idx}-fix",
                    )
                    data = _parse_json_object(resp.text or "")
                    result = validate_fn(data) if validate_fn is not None else data
                    return result, model_name
                except Exception as exc:
                    err_s = str(exc).replace("\n", " ").strip()
                    err_low = err_s.lower()
                    # If this model rejects thinking_config, fall back to plain config immediately on the same model.
                    if (
                        model_name not in no_thinking_models
                        and use_cfg is not plain_cfg
                        and ("thinking" in err_low or ("invalid_argument" in err_low and "400" in err_low))
                    ):
                        log(f"  [{label}] {model_name} rejected thinking_config; retrying without it")
                        no_thinking_models.add(model_name)
                        continue

                    short_err = f"{model_name} (r{round_idx}): {err_s[:160]}"
                    errors.append(short_err)
                    log(f"  [{label}] retry after error: {short_err}")

                    if _is_missing_model_error(exc):
                        dead_models.add(model_name)
                        break

                    if _is_transient_gemini_error(exc):
                        round_had_transient = True
                        # Brief jitter before trying the next model so we rotate off overloaded endpoints quickly.
                        if model_idx < len(live_models) - 1:
                            sleep_s = round(0.8 + random.uniform(0.2, 0.9), 2)
                            left = wall_budget_sec - (time.monotonic() - started) - min_call_timeout_sec
                            if left > 0:
                                time.sleep(min(sleep_s, left))
                        break

                    # Validation / JSON parse error: retry once on same model, then rotate.
                    if parse_try == 2:
                        break
            if budget_exhausted:
                break

        if not budget_exhausted and round_idx < max_rounds and round_had_transient:
            remaining = wall_budget_sec - (time.monotonic() - started)
            backoff_s = min(12.0, (2.0 * (2 ** (round_idx - 1))) + random.uniform(0.4, 1.4))
            if remaining > backoff_s + min_call_timeout_sec:
                log(f"  [{label}] all models busy (503/429/timeout); waiting {backoff_s:.1f}s before round {round_idx + 1}/{max_rounds}...")
                time.sleep(backoff_s)
            else:
                break

    if errors:
        # Keep the latest error per model (up to 4) so root causes across models stay visible.
        latest_by_model: dict[str, str] = {}
        for err in errors:
            model_key = err.split(" (", 1)[0]
            latest_by_model[model_key] = err
        summary = " | ".join(list(latest_by_model.values())[-4:])
    else:
        summary = "no available Gemini models"
    raise RuntimeError(f"{label} generation failed after {max_rounds} rounds: {summary}")


def _make_genai_client(api_key: str, timeout_ms: int = 85000) -> Any:
    """Create a Gemini client with a per-request HTTP timeout (backed by our daemon-thread hard cap)."""
    from google import genai
    from google.genai import types

    try:
        return genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=timeout_ms))
    except Exception:
        return genai.Client(api_key=api_key)


def _generate_content_with_timeout(
    client: Any,
    model_name: str,
    contents: str,
    config: Any,
    timeout_sec: float = 35.0,
    label: str = "request",
) -> Any:
    """Run client.models.generate_content in a daemon thread with a HARD wall-clock timeout.

    Guarantees a stalled Gemini socket or SDK retry loop can NEVER hang GitHub Actions past `timeout_sec`.
    """
    import threading
    import time

    log(f"  [gemini] calling {label} ({model_name}, max {timeout_sec:.0f}s)...")
    t0 = time.monotonic()
    box: dict[str, Any] = {}

    def _worker() -> None:
        try:
            box["resp"] = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
        except Exception as exc:
            box["err"] = exc

    th = threading.Thread(target=_worker, daemon=True)
    th.start()
    th.join(timeout=timeout_sec)
    elapsed = time.monotonic() - t0
    if th.is_alive():
        raise TimeoutError(f"Gemini {label} timed out after {timeout_sec:.0f}s on {model_name}")
    if "err" in box:
        raise box["err"]
    log(f"  [gemini] {label} completed in {elapsed:.1f}s ({model_name})")
    return box.get("resp")


def _pick_unique_topic(
    video_format: str,
    history: dict[str, Any],
    api_key: str,
    test_offline: bool,
    remake_top: bool = False,
) -> str:
    """Pick a completely fresh, interesting topic never used in prior runs (optionally iterating on top performers)."""
    used_norm = {re.sub(r"[^a-z0-9]+", " ", t.lower()).strip() for t in history.get("used_topics", []) + history.get("used_titles", [])}
    starters = STARTER_TOPICS_SHORT if video_format == "short" else STARTER_TOPICS_LONG
    for st in starters:
        st_norm = re.sub(r"[^a-z0-9]+", " ", st.lower()).strip()
        if st_norm and st_norm not in used_norm:
            return st
    if remake_top:
        for top_t in history.get("top_topics", []):
            base = re.sub(r"\s*#shorts\s*$", "", str(top_t or ""), flags=re.IGNORECASE).strip()
            if not base:
                continue
            cand = (
                f"{base} (Part 2)"
                if video_format == "long"
                else re.sub(r"^5\s+Most\s+", "5 More Most ", base, flags=re.IGNORECASE)
            )
            if cand.lower() == base.lower():
                cand = f"{base} — Part 2"
            cand_norm = re.sub(r"[^a-z0-9]+", " ", cand.lower()).strip()
            if cand_norm and cand_norm not in used_norm:
                return cand
    pool = DEFAULT_TOPICS_SHORT if video_format == "short" else DEFAULT_TOPICS_LONG

    # Try Gemini fresh topic invention first during real runs so videos stay endlessly diverse!
    if api_key and not test_offline:
        try:
            from google.genai import types

            client = _make_genai_client(api_key)
            avoid = "\n".join(f"- {t}" for t in history.get("used_topics", [])[-25:]) or "- (none yet)"
            if video_format == "short":
                style_hint = (
                    "Invent ONE captivating, heavily photographed '5 Most Beautiful ...' visual countdown topic "
                    "STRICTLY inside the 'MOST BEAUTIFUL' niche: most beautiful currencies and banknotes, animals, birds, "
                    "tribes and traditional cultures, places, islands, beaches, flowers, gardens, waterfalls, lakes, forests, "
                    "butterflies, horses, big cats, fish, gemstones, traditional outfits, castles, palaces, mosques, libraries, "
                    "cathedrals, villages, or anything genuinely classified as breathtakingly beautiful. "
                    "Respectful, accurate, real-world subjects ONLY — avoid invisible/unphotographed topics."
                )
            else:
                style_hint = (
                    "Invent ONE captivating documentary topic STRICTLY inside the 'MOST BEAUTIFUL' niche "
                    "(most beautiful currencies, animals, tribes and living cultures, places, birds, flowers, gemstones, "
                    "architecture, traditional attire, or natural wonders around the world)."
                )
            prompt = (
                f"{style_hint}\n"
                f"STRICT RULE: Do NOT repeat or closely resemble ANY of these previously used topics:\n{avoid}\n"
                'Return ONLY JSON: {"topic": "One clear short topic line"}'
            )
            for model_name in _gemini_models():
                try:
                    resp = _generate_content_with_timeout(
                        client,
                        model_name,
                        prompt,
                        types.GenerateContentConfig(response_mime_type="application/json"),
                        timeout_sec=25.0,
                        label="topic",
                    )
                    candidate = re.sub(r"\s+", " ", str(_parse_json_object(resp.text or "").get("topic") or "")).strip()
                    norm_c = re.sub(r"[^a-z0-9]+", " ", candidate.lower()).strip()
                    if candidate and len(candidate) >= 12 and norm_c not in used_norm:
                        return candidate
                except Exception as exc:
                    err_s = str(exc)
                    log(f"  [topic] {model_name} failed ({err_s[:100]})")
                    if _is_missing_model_error(exc) or _is_transient_gemini_error(exc):
                        time.sleep(0.5)
                        continue
                    break
        except Exception as exc:
            log(f"  [topic] using fallback pool ({str(exc)[:120]})")

    unused = [t for t in pool if re.sub(r"[^a-z0-9]+", " ", t.lower()).strip() not in used_norm]
    choices = unused if unused else list(pool)
    return secrets.SystemRandom().choice(choices)


def _has_audio_stream(media_path: Path) -> bool:
    """Return True if a video/media file contains an actual audio stream with nonzero duration."""
    if not media_path.is_file():
        return False
    try:
        res = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "a:0",
                "-show_entries", "stream=codec_type",
                "-of", "csv=p=0",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return res.returncode == 0 and "audio" in res.stdout.strip().lower()
    except Exception:
        return False


def generate_script_with_gemini(
    topic: str,
    video_format: str,
    api_key: str,
) -> dict[str, Any]:
    """Generate a unique educational Long-Form script using Gemini."""
    from google import genai
    from google.genai import types

    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing. Add it in GitHub Settings -> Secrets and variables -> Actions.")

    client = _make_genai_client(api_key)
    prompt = f"""Write ONE completely original Long-Form educational YouTube script strictly about: "{topic}"

WRITE FOR THE EAR, NOT THE EYE (strictly topic-agnostic — applies to ANY niche):
- Straight to the point. Zero filler, zero fluff, zero throat-clearing intros.
- Every chapter MUST deliver genuinely new, surprising knowledge the viewer didn't know before.
- End every chapter with a crisp, satisfying closing line that lands the point cleanly before moving seamlessly to the next point.
- Make the pacing captivating, irresistible, and deeply professional — hold viewers strictly through curiosity, fresh insight, and momentum (NEVER beg or persuade them to stay, subscribe, or keep watching).
- Use natural contractions everywhere appropriate (`don't`, `it's`, `can't`, `there's`, `you'll`, `we're`, `that's`, `isn't`).
- Vary sentence length deliberately: mix short 3–6 word punchy lines with medium flowing sentences. Never write monotonous textbook blocks.
- Use punctuation (`—`, `...`, commas) to guide natural breathing and dramatic pauses before key reveals.
- For EVERY scene, output BOTH:
  * `caption_text`: exact spelling for clean on-screen subtitles.
  * `tts_text`: natural phonetic respelling ONLY when there is a tricky proper noun, foreign name, acronym, or technical/medical term so Kokoro ONNX pronounces it cleanly; otherwise copy `caption_text` exactly.
- Mark `is_major_reveal: true` ONLY on a chapter right BEFORE a major twist/reveal (adds a 300–400 ms dramatic pause; normal chapters get a tight 150–250 ms pause).

Include all of these (do not skip any):
- Chosen Topic: "{topic}"
- Clickable Title: short, clear title with the main topic keyword
- Thumbnail Idea: simple high-contrast visual concept + 2-3 bold words
- 5-Second Hook: 1 punchy line delivering the title's promise immediately
- Chapters & Scenes: 5 distinct chapters, 2-4 crisp scenes each (~4s visual pacing), pairing ear-first narration with exact real-world [VISUAL / B-ROLL] cues, bold on-screen highlights, and subtle Wikimedia [SFX / MUSIC] cues
- Ending & Comment Prompt: 1-sentence main takeaway + 1 easy question to spark comments
- Hashtags: 3-5 specific hashtags matching the exact topic

Return ONLY valid JSON (no markdown fences, no commentary):
{{
  "chosen_topic": "{topic}",
  "video_title": "Short clickable title under 65 chars with main keyword",
  "thumbnail_idea": {{"visual": "High-contrast visual concept", "words": "2-3 BOLD WORDS"}},
  "hook_5s": "1 punchy spoken hook line with natural contractions.",
  "ending_takeaway": "1-sentence main takeaway",
  "comment_question": "1 easy question to spark comments",
  "hashtags": ["#TopicTag1", "#TopicTag2", "#TopicTag3"],
  "chapters": [
    {{
      "chapter_title": "Short Chapter Title",
      "is_major_reveal": false,
      "pause_after_ms": 200,
      "scenes": [
        {{
          "caption_text": "Exact spelling for subtitles — punchy, conversational, contractions used.",
          "tts_text": "Exact phonetic spelling if any tricky proper noun/term, else identical to caption_text.",
          "visual_cue": "Exact real-world B-roll or image query searchable on stock libraries",
          "on_screen_text": "2-5 WORD HIGHLIGHT",
          "sfx_music_cue": "whoosh or rumble or chime or tick"
        }}
      ]
    }}
  ]
}}"""

    def _validate_script(data: dict[str, Any]) -> dict[str, Any]:
        chapters = data.get("chapters") or []
        if not chapters or not any(ch.get("scenes") for ch in chapters):
            raise ValueError("Gemini returned zero scenes.")
        return _normalize_script(data, topic, video_format)

    try:
        script, used_model = _generate_json_with_resilience(
            client,
            prompt,
            label="script",
            timeout_sec=50.0,
            max_rounds=3,
            wall_budget_sec=240.0,
            validate_fn=_validate_script,
        )
        log(f"  [script] generated with {used_model}")
        return script
    except Exception as exc:
        raise RuntimeError(f"Script generation failed: {exc}") from exc


def _normalize_script(data: dict[str, Any], topic: str, video_format: str) -> dict[str, Any]:
    is_short = video_format == "short"
    raw_title = re.sub(r"\s+", " ", str(data.get("video_title") or topic)).strip()
    if is_short and "#shorts" not in raw_title.lower():
        raw_title = f"{raw_title[:82].strip()} #Shorts"
    else:
        raw_title = raw_title[:90].strip()

    chapters_out: list[dict[str, Any]] = []
    for ch_idx, ch in enumerate(data.get("chapters") or [], start=1):
        scenes_out: list[dict[str, str]] = []
        for sc in ch.get("scenes") or []:
            caption_text = re.sub(r"\s+", " ", str(sc.get("caption_text") or sc.get("narration") or "")).strip()
            tts_text = re.sub(r"\s+", " ", str(sc.get("tts_text") or caption_text)).strip()
            if not caption_text and not tts_text:
                continue
            caption_text = caption_text or tts_text
            tts_text = tts_text or caption_text
            scenes_out.append(
                {
                    "narration": caption_text,
                    "caption_text": caption_text,
                    "tts_text": tts_text,
                    "visual_cue": re.sub(r"\s+", " ", str(sc.get("visual_cue") or topic)).strip()[:120],
                    "on_screen_text": re.sub(r"\s+", " ", str(sc.get("on_screen_text") or "")).strip()[:40],
                    "sfx_music_cue": re.sub(r"\s+", " ", str(sc.get("sfx_music_cue") or "whoosh")).strip()[:40],
                }
            )
        if scenes_out:
            ch_title = re.sub(r"\s+", " ", str(ch.get("chapter_title") or f"Section {ch_idx}")).strip()
            is_reveal = bool(ch.get("is_major_reveal"))
            raw_pause = ch.get("pause_after_ms")
            try:
                pause_val = int(raw_pause) if raw_pause is not None else (REVEAL_PAUSE_MS if is_reveal else NORMAL_PAUSE_MS)
            except (TypeError, ValueError):
                pause_val = REVEAL_PAUSE_MS if is_reveal else NORMAL_PAUSE_MS
            chapters_out.append(
                {
                    "chapter_title": ch_title,
                    "is_major_reveal": is_reveal,
                    "pause_after_ms": clamp_pause_ms(pause_val, is_major_reveal=is_reveal),
                    "scenes": scenes_out,
                }
            )

    if not chapters_out:
        raise ValueError("Normalized script has zero valid scenes.")

    thumb_raw = data.get("thumbnail_idea")
    if isinstance(thumb_raw, dict):
        thumb = {
            "visual": str(thumb_raw.get("visual") or f"High-contrast hero shot of {topic}").strip(),
            "words": " ".join(str(thumb_raw.get("words") or "HOW IT WORKS").strip().upper().split()[:3]),
        }
    else:
        thumb = {"visual": f"High-contrast hero shot of {topic}", "words": "HOW IT WORKS"}

    hook = re.sub(
        r"\s+", " ", str(data.get("hook_5s") or data.get("hook") or f"Here's the real story behind {topic}.")
    ).strip()

    return {
        "format": video_format,
        "chosen_topic": str(data.get("chosen_topic") or topic).strip(),
        "video_title": raw_title,
        "thumbnail_idea": thumb,
        "hook": hook,
        "hook_5s": hook,
        "ending_takeaway": str(data.get("ending_takeaway") or "").strip(),
        "comment_question": str(data.get("comment_question") or "What should we explain next?").strip(),
        "hashtags": _normalize_hashtags(data.get("hashtags"), topic),
        "chapters": chapters_out,
    }


def _build_offline_test_script(topic: str, video_format: str) -> dict[str, Any]:
    """Deterministic 2-beat script ONLY used for local --test-offline FFmpeg verification."""
    return _normalize_script(
        {
            "chosen_topic": topic,
            "video_title": f"{topic[:55]} #Shorts" if video_format == "short" else topic[:65],
            "thumbnail_idea": {"visual": "Bold rocket engine flame cutaway", "words": "PURE PHYSICS"},
            "hook_5s": "It shouldn't even lift off... yet it punches straight into orbit.",
            "ending_takeaway": "Every push backward buys an equal push up.",
            "comment_question": "Which machine should we break down next?",
            "hashtags": ["#Rockets", "#Science", "#HowItWorks"],
            "chapters": [
                {
                    "chapter_title": "Equal and Opposite",
                    "is_major_reveal": True,
                    "pause_after_ms": 350,
                    "scenes": [
                        {
                            "caption_text": "It doesn't push off the ground. A rocket throws blazing hot gas backward—hard.",
                            "tts_text": "It doesn't push off the ground. A rocket throws blazing hot gas backward — hard.",
                            "visual_cue": "rocket launch engine flame",
                            "on_screen_text": "EQUAL AND OPPOSITE",
                            "sfx_music_cue": "whoosh",
                        },
                        {
                            "caption_text": "That's the whole secret. No air required.",
                            "tts_text": "That's the whole secret. No air required.",
                            "visual_cue": "space rocket rising sky",
                            "on_screen_text": "NO AIR NEEDED",
                            "sfx_music_cue": "impact",
                        },
                    ],
                },
                {
                    "chapter_title": "Straight to Orbit",
                    "is_major_reveal": False,
                    "pause_after_ms": 200,
                    "scenes": [
                        {
                            "caption_text": "Every pound of thrust going down... shoves the entire ship straight up.",
                            "tts_text": "Every pound of thrust going down... shoves the entire ship straight up.",
                            "visual_cue": "rocket rising through clouds",
                            "on_screen_text": "THRUST LIFTS OFF",
                            "sfx_music_cue": "chime",
                        },
                    ],
                },
            ],
        },
        topic,
        video_format,
    )


def _select_short_bgm(topic: str, bgm_arg: str = "auto", last_bgm_id: str = "") -> tuple[Path | None, str]:
    """Select one of the 4 user-uploaded background music tracks, rotating so consecutive Shorts differ."""
    raw = (bgm_arg or "auto").strip()
    if raw and raw.lower() != "auto":
        for track in SHORT_BGM_TRACKS:
            if raw == track["id"] or raw == track["path"].name:
                if track["path"].is_file():
                    return track["path"], track["id"]
        custom = Path(raw)
        if custom.is_file():
            return custom, custom.name

    lower = (topic or "").lower()
    mood_matches: list[dict[str, Any]] = []
    for track_id in ("3", "1", "4", "2"):
        track = next(t for t in SHORT_BGM_TRACKS if t["id"] == track_id)
        if track["path"].is_file() and any(kw in lower for kw in track["keywords"]):
            mood_matches.append(track)

    if mood_matches:
        non_repeat = [t for t in mood_matches if t["id"] != last_bgm_id]
        chosen = non_repeat[0] if non_repeat else mood_matches[0]
        if chosen["id"] != last_bgm_id:
            return chosen["path"], chosen["id"]

    available = [t for t in SHORT_BGM_TRACKS if t["path"].is_file()]
    if not available:
        return None, ""
    non_repeat_all = [t for t in available if t["id"] != last_bgm_id]
    chosen = secrets.SystemRandom().choice(non_repeat_all if non_repeat_all else available)
    return chosen["path"], chosen["id"]


def _count_words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9'\u2019-]+", str(text or "")))


def _normalize_subject_type(val: Any) -> str:
    s = re.sub(r"[^a-z_]+", "_", str(val or "").strip().lower()).strip("_")
    return s if s in VALID_SUBJECT_TYPES else "real_photo"


def _merge_forbidden_terms(raw_terms: Any) -> list[str]:
    merged: list[str] = []
    if isinstance(raw_terms, list):
        for t in raw_terms:
            tc = re.sub(r"\s+", " ", str(t or "")).strip()[:40]
            if tc:
                merged.append(tc)
    for dt in DEFAULT_VISUAL_FORBIDDEN_TERMS:
        if dt.lower() not in {x.lower() for x in merged}:
            merged.append(dt)
    return merged[:18]


def _check_complete_sentence(text: str, field_name: str, *, auto_period: bool = False) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        raise ValueError(f"{field_name} is empty.")
    if clean[-1] not in ".?!":
        if not auto_period:
            raise ValueError(f"{field_name} must end with terminal punctuation (., ?, !): {clean!r}")
        clean = f"{clean}."
    last_word = re.sub(r"[^a-zA-Z]+$", "", clean[:-1].strip().split()[-1]).lower() if clean[:-1].strip() else ""
    if not last_word or last_word in DANGLING_END_WORDS:
        raise ValueError(f"{field_name} ends on dangling word {last_word!r}: {clean!r}")
    if re.search(r"\bmade\s+of[.?!]$", clean, flags=re.IGNORECASE):
        raise ValueError(f"{field_name} ends mid-clause ('made of'): {clean!r}")
    return clean


def _to_strict_showrunner_json(listicle: dict[str, Any]) -> dict[str, Any]:
    """Export the exact requested short-form showrunner JSON schema with zero extra/ASR fields."""
    hook = listicle["hook"]
    cta = listicle["cta"]
    return {
        "title": listicle["title"],
        "hook": {
            "caption_text": hook["caption_text"],
            "tts_text": hook["tts_text"],
            "visual_query": hook["visual_query"],
            "subject_type": hook["subject_type"],
            "forbidden_terms": list(hook["forbidden_terms"]),
        },
        "items": [
            {
                "rank": int(it["rank"]),
                "label": it["label"],
                "caption_text": it["caption_text"],
                "tts_text": it["tts_text"],
                "visual_query": it["visual_query"],
                "subject_type": it["subject_type"],
                "forbidden_terms": list(it["forbidden_terms"]),
            }
            for it in listicle["items"]
        ],
        "cta": {
            "caption_text": cta["caption_text"],
            "tts_text": cta["tts_text"],
            "comment_question": cta["comment_question"],
        },
    }


def generate_visual_listicle_with_gemini(
    topic: str,
    api_key: str,
    avoid_items: list[str] | None = None,
) -> dict[str, Any]:
    """Strict short-form video showrunner generator (hard fact gate, sentence lock, separate caption/tts, clean overlays)."""
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing. Add it in GitHub Settings -> Secrets and variables -> Actions.")

    client = _make_genai_client(api_key)
    avoid_block = ""
    if avoid_items:
        avoid_list = ", ".join(dict.fromkeys(x for x in avoid_items[-40:] if x))
        if avoid_list:
            avoid_block = f"\nNEVER reuse any of these previously featured items: {avoid_list}\n"

    prompt = f"""Create a visual YouTube Short countdown (NO voiceover) strictly about: "{topic}"
{avoid_block}
Rules:
- Pick 5 real, famous, heavily photographed items that strictly match "{topic}" (use exact official/Wikipedia names; reduce to 3-4 rather than padding off-topic filler).
- `label`: 1-4 crisp words shown on a black title card before each item's photo/video.
- `caption_text`: ONE short, accurate, captivating sentence (7-13 words) shown on the photo/video for 3.5 seconds. Plain English, complete sentence ending with `.`, `!`, or `?`.
- `visual_query`: exact subject name + clear photo description for real Wikimedia/stock search.
- `subject_type`: one of `real_photo`, `drone`, `macro`, `diagram`, `map`.
- `forbidden_terms`: include `["watercolor", "sketch", "cartoon", "costume", "green screen"]`.
- `hook.caption_text`: crisp topic headline matching `title`.
- `cta.comment_question`: short closing question for viewers.

Return ONLY valid JSON:
{{
  "title": "{topic}",
  "hook": {{
    "caption_text": "",
    "visual_query": "",
    "subject_type": "real_photo",
    "forbidden_terms": ["watercolor", "sketch", "cartoon", "costume", "green screen"]
  }},
  "items": [
    {{
      "rank": 5,
      "label": "",
      "caption_text": "",
      "visual_query": "",
      "subject_type": "real_photo",
      "forbidden_terms": ["watercolor", "sketch", "cartoon", "costume", "green screen"]
    }}
  ],
  "cta": {{
    "caption_text": "",
    "comment_question": ""
  }}
}}"""

    try:
        normalized, used_model = _generate_json_with_resilience(
            client,
            prompt,
            label="listicle",
            timeout_sec=75.0,
            max_rounds=3,
            wall_budget_sec=300.0,
            max_output_tokens=1400,
            validate_fn=lambda data: _normalize_listicle(data, topic, strict=True),
        )
        log(f"  [listicle] generated with {used_model} ({len(normalized['items'])} items, {normalized['total_spoken_words']} words)")
        return _verify_listicle_with_gemini(normalized, topic, client, used_model)
    except Exception as exc:
        raise RuntimeError(f"Listicle generation failed: {exc}") from exc


def _verify_listicle_with_gemini(
    listicle: dict[str, Any],
    topic: str,
    client: Any,
    model_name: str,
) -> dict[str, Any]:
    """Quick factual premise audit: ensure every item literally satisfies the topic title."""
    compact = _to_strict_showrunner_json(listicle)
    audit_prompt = f"""Check if every item literally matches "{listicle['title']}" (Topic: "{topic}").
JSON: {json.dumps(compact, ensure_ascii=False)}

If every item is real, heavily photographed, and strictly matches the title with complete sentences, return {{"ok": true, "items": []}}.
Otherwise return the FULL revised JSON (`title`, `hook`, `items`, `cta`) replacing or dropping any off-topic item."""
    try:
        verdict, _ = _generate_json_with_resilience(
            client,
            audit_prompt,
            label="audit",
            timeout_sec=35.0,
            max_rounds=2,
            wall_budget_sec=75.0,
            preferred_model=model_name,
            max_output_tokens=1200,
        )
        revised_items = verdict.get("items") or []
        if isinstance(revised_items, list) and len(revised_items) >= 2:
            merged = {
                "title": verdict.get("title") or listicle["title"],
                "hook": verdict.get("hook") or listicle["hook"],
                "items": revised_items,
                "cta": verdict.get("cta") or listicle["cta"],
            }
            checked = _normalize_listicle(merged, topic, strict=True)
            log(f"  [audit] revised script to pass hard premise gate ({len(checked['items'])} items, {checked['total_spoken_words']} words)")
            return checked
        log(f"  [audit] all {len(listicle['items'])} items passed hard premise gate for '{listicle['title']}'")
    except Exception as exc:
        log(f"  [audit] keeping primary script ({str(exc)[:80]})")
    return listicle


def _replace_missing_listicle_item_with_gemini(
    topic: str,
    missing_item: dict[str, Any],
    keep_names: list[str],
    rejected_names: list[str],
    api_key: str,
) -> dict[str, Any] | None:
    """Replace ONE item that lacked verified media with a famous, heavily photographed alternative that strictly satisfies the title premise."""
    if not api_key:
        return None

    avoid_all = list(dict.fromkeys([n for n in (keep_names + rejected_names) if n]))
    prompt = f"""In a YouTube Short titled "{topic}", item #{missing_item['rank']} ("{missing_item['label']}") did NOT have a verified high-resolution real photo or video available.

Pick ONE replacement item that:
1. STRICTLY satisfies EVERY constraint in "{topic}" (NEVER pad with loosely related ruins, masonry, or generic filler).
2. Is famous, real, and heavily photographed with a real English Wikipedia article and free Wikimedia Commons photos.
3. Uses a complete 10–14 word sentence ending with `.`, `?`, or `!` (no dangling words).
4. Provides exact spelling in `caption_text` and phonetic respelling in `tts_text` for any tricky proper nouns or foreign/technical terms.
5. Is NOT any of these: {json.dumps(avoid_all, ensure_ascii=False)}

Return ONLY valid JSON:
{{
  "rank": {int(missing_item['rank'])},
  "label": "1-4 crisp words",
  "caption_text": "10-14 word complete sentence with exact spelling.",
  "tts_text": "Same sentence with phonetic respellings if needed.",
  "visual_query": "Exact subject name + clear visual description",
  "subject_type": "real_photo",
  "forbidden_terms": ["watercolor", "sketch", "cartoon", "costume", "green screen"]
}}"""
    client = _make_genai_client(api_key)
    try:
        raw, _ = _generate_json_with_resilience(
            client,
            prompt,
            label="replace_item",
            timeout_sec=25.0,
            max_rounds=2,
            wall_budget_sec=50.0,
        )
        label = re.sub(r"\s+", " ", str(raw.get("label") or raw.get("name") or "")).strip()[:40]
        if not label:
            return None
        key = re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()
        avoid_keys = {re.sub(r"[^a-z0-9]+", " ", x.lower()).strip() for x in avoid_all}
        if not key or key in avoid_keys:
            return None
        caption_text = _check_complete_sentence(str(raw.get("caption_text") or ""), "replacement.caption_text")
        tts_text = _check_complete_sentence(str(raw.get("tts_text") or caption_text), "replacement.tts_text")
        visual_query = re.sub(r"\s+", " ", str(raw.get("visual_query") or label)).strip()[:90]
        forbidden = _merge_forbidden_terms(raw.get("forbidden_terms"))
        subject_type = _normalize_subject_type(raw.get("subject_type"))
        return {
            "rank": int(missing_item["rank"]),
            "label": label,
            "name": label,
            "canonical_name": label,
            "must_match_terms": [],
            "forbidden_terms": forbidden,
            "fact": caption_text,
            "caption_text": caption_text,
            "tts_text": tts_text,
            "visual_query": visual_query,
            "visual_cue": visual_query,
            "subject_type": subject_type,
            "on_screen_text": label.upper(),
            "search_queries": list(dict.fromkeys([label, visual_query]))[:4],
            "sfx_cue": missing_item.get("sfx_cue") or "whoosh",
        }
    except Exception as exc:
        log(f"  [replace] could not get valid substitute item: {str(exc)[:100]}")
        return None


def _normalize_listicle(data: dict[str, Any], topic: str, *, strict: bool = False) -> dict[str, Any]:
    raw_items = data.get("items") or []
    items_out: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for idx, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            continue
        label = re.sub(r"\s+", " ", str(raw.get("label") or raw.get("name") or "")).strip()[:40]
        label_key = re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()
        if not label or not label_key or label_key in seen_names:
            continue
        seen_names.add(label_key)

        rank_num = int(raw.get("rank") or (len(raw_items) - idx))
        fallback_fact = re.sub(r"\s+", " ", str(raw.get("fact") or "")).strip()
        default_cap = f"Number {rank_num}, {label} — {fallback_fact}" if fallback_fact else f"Number {rank_num}, {label}."
        if default_cap[-1] not in ".?!":
            default_cap += "."

        cap_raw = re.sub(r"\s+", " ", str(raw.get("caption_text") or default_cap)).strip()
        tts_raw = re.sub(r"\s+", " ", str(raw.get("tts_text") or cap_raw)).strip()
        caption_text = _check_complete_sentence(cap_raw, f"item[{idx}].caption_text", auto_period=True)
        tts_text = _check_complete_sentence(tts_raw, f"item[{idx}].tts_text", auto_period=True)

        item_wc = _count_words(caption_text)
        if strict and (item_wc < 4 or item_wc > 28):
            raise ValueError(f"item[{idx}] info word count {item_wc} out of safe range (target 7-13): {caption_text!r}")

        visual_query = re.sub(r"\s+", " ", str(raw.get("visual_query") or raw.get("visual_cue") or label)).strip()[:95]
        subject_type = _normalize_subject_type(raw.get("subject_type"))
        forbidden_terms = _merge_forbidden_terms(raw.get("forbidden_terms"))

        canonical_name = re.sub(r"\s+", " ", str(raw.get("canonical_name") or label)).strip()[:52]
        anchored_queries = [label]
        if canonical_name.lower() != label.lower():
            anchored_queries.append(canonical_name)
        if label.lower() in visual_query.lower() or canonical_name.lower() in visual_query.lower():
            anchored_queries.append(visual_query)
        else:
            anchored_queries.append(f"{label} {visual_query}"[:95])
        for q in (raw.get("search_queries") or []):
            qc = re.sub(r"\s+", " ", str(q or "")).strip()[:80]
            if qc and (label.lower() in qc.lower() or canonical_name.lower() in qc.lower()):
                anchored_queries.append(qc)
        deduped_queries = list(dict.fromkeys(q for q in anchored_queries if q))[:4]

        raw_must = raw.get("must_match_terms")
        must_match_terms = (
            [re.sub(r"\s+", " ", str(x)).strip()[:40] for x in raw_must if str(x).strip()][:3]
            if isinstance(raw_must, list)
            else []
        )

        items_out.append(
            {
                "rank": rank_num,
                "label": label,
                "name": label,
                "canonical_name": canonical_name,
                "must_match_terms": must_match_terms,
                "forbidden_terms": forbidden_terms,
                "fact": caption_text,
                "caption_text": caption_text,
                "tts_text": tts_text,
                "visual_query": visual_query,
                "visual_cue": visual_query,
                "subject_type": subject_type,
                "on_screen_text": re.sub(r"\s+", " ", str(raw.get("on_screen_text") or label)).strip()[:36],
                "search_queries": deduped_queries,
                "sfx_cue": re.sub(r"\s+", " ", str(raw.get("sfx_cue") or "whoosh")).strip()[:32],
            }
        )
        if len(items_out) >= 5:
            break

    # NEVER pad off-topic filler just to hit 5; require at least 2 genuine matches.
    if len(items_out) < 2:
        raise ValueError(f"Listicle returned fewer than 2 verified items ({len(items_out)}).")

    items_out.sort(key=lambda x: x["rank"], reverse=True)
    for pos, item in enumerate(items_out):
        item["rank"] = len(items_out) - pos

    title = re.sub(r"\s+", " ", str(data.get("title") or data.get("video_title") or topic)).strip()[:90]
    video_title = title if "#shorts" in title.lower() else f"{title[:82].strip()} #Shorts"

    raw_hook = data.get("hook")
    if isinstance(raw_hook, dict):
        hook_cap_raw = str(raw_hook.get("caption_text") or data.get("hook_3s") or f"{title}!")
        hook_tts_raw = str(raw_hook.get("tts_text") or hook_cap_raw)
        hook_vq = re.sub(r"\s+", " ", str(raw_hook.get("visual_query") or items_out[-1]["visual_query"])).strip()[:95]
        hook_st = _normalize_subject_type(raw_hook.get("subject_type"))
        hook_forbid = _merge_forbidden_terms(raw_hook.get("forbidden_terms"))
    else:
        hook_cap_raw = str(raw_hook or data.get("hook_3s") or f"{title}!")
        hook_tts_raw = hook_cap_raw
        hook_vq = items_out[-1]["visual_query"]
        hook_st = items_out[-1]["subject_type"]
        hook_forbid = list(DEFAULT_VISUAL_FORBIDDEN_TERMS)

    hook_cap = _check_complete_sentence(hook_cap_raw, "hook.caption_text", auto_period=True)
    hook_tts = _check_complete_sentence(hook_tts_raw, "hook.tts_text", auto_period=True)
    hook_wc = _count_words(hook_tts)
    if strict and (hook_wc < 3 or hook_wc > 16):
        raise ValueError(f"hook spoken word count {hook_wc} out of range (target 4-7): {hook_tts!r}")

    raw_cta = data.get("cta")
    if isinstance(raw_cta, dict):
        cta_q_raw = str(raw_cta.get("comment_question") or data.get("comment_question") or "Which one surprised you most?")
        cta_cap_raw = str(raw_cta.get("caption_text") or cta_q_raw)
        cta_tts_raw = str(raw_cta.get("tts_text") or cta_cap_raw)
    else:
        cta_q_raw = str(data.get("comment_question") or "Which one surprised you most?")
        cta_cap_raw = str(data.get("ending_takeaway") or cta_q_raw)
        cta_tts_raw = cta_cap_raw

    cta_q = _check_complete_sentence(cta_q_raw, "cta.comment_question", auto_period=True)
    cta_cap = _check_complete_sentence(cta_cap_raw, "cta.caption_text", auto_period=True)
    cta_tts = _check_complete_sentence(cta_tts_raw, "cta.tts_text", auto_period=True)

    total_spoken_words = _count_words(hook_tts) + sum(_count_words(it["tts_text"]) for it in items_out) + _count_words(cta_tts)

    intro_raw = str(title).upper()
    words = intro_raw.split()
    mid = max(1, (len(words) + 1) // 2)
    intro_title = "\n".join([" ".join(words[:mid]), " ".join(words[mid:])]) if len(words) > 3 else intro_raw

    tags = _normalize_hashtags(data.get("hashtags"), topic)
    if "#shorts" not in {t.lower() for t in tags}:
        if len(tags) >= 5:
            tags[-1] = "#Shorts"
        else:
            tags.append("#Shorts")

    return {
        "format": "short",
        "mode": "showrunner_listicle",
        "title": title,
        "chosen_topic": topic,
        "video_title": video_title,
        "intro_title": intro_title,
        "hook": {
            "caption_text": hook_cap,
            "tts_text": hook_tts,
            "visual_query": hook_vq,
            "subject_type": hook_st,
            "forbidden_terms": hook_forbid,
        },
        "hook_3s": hook_cap,
        "pacing_sec": LISTICLE_ITEM_SEC,
        "cta": {
            "caption_text": cta_cap,
            "tts_text": cta_tts,
            "comment_question": cta_q,
        },
        "ending_takeaway": cta_cap,
        "outro_cta": "FOLLOW FOR MORE",
        "comment_question": cta_q,
        "hashtags": tags,
        "total_spoken_words": total_spoken_words,
        "items": items_out,
    }


def _build_offline_listicle(topic: str) -> dict[str, Any]:
    """Deterministic Top-5 showrunner listicle ONLY used for local --test-offline FFmpeg verification."""
    return _normalize_listicle(
        {
            "title": topic or "5 Cities Carved Straight Into Living Rock",
            "hook": {
                "caption_text": "Five cities carved straight into rock!",
                "tts_text": "Five cities carved straight into rock!",
                "visual_query": "Petra Al-Khazneh sandstone facade",
                "subject_type": "real_photo",
                "forbidden_terms": ["watercolor", "sketch", "cartoon", "costume", "green screen"],
            },
            "items": [
                {
                    "rank": 5,
                    "label": "Vardzia",
                    "caption_text": "Number five, Vardzia — Georgia's cave monastery hollowed straight out of sheer cliffside rock.",
                    "tts_text": "Number five, Vardzia, Georgia's cave monastery hollowed straight out of sheer cliffside rock.",
                    "visual_query": "Vardzia cave monastery Georgia cliff",
                    "subject_type": "real_photo",
                    "forbidden_terms": ["watercolor", "sketch", "cartoon"],
                },
                {
                    "rank": 4,
                    "label": "Ellora Kailash",
                    "caption_text": "Number four, Kailash Temple at Ellora — carved top-down from one solid basalt cliff.",
                    "tts_text": "Number four, Kailash Temple at Ellora, carved top-down from one solid basalt cliff.",
                    "visual_query": "Kailasa Temple Ellora Caves India",
                    "subject_type": "drone",
                    "forbidden_terms": ["watercolor", "sketch", "cartoon"],
                },
                {
                    "rank": 3,
                    "label": "Lalibela",
                    "caption_text": "Number three, Lalibela — eleven Ethiopian churches chiseled deep beneath solid volcanic bedrock.",
                    "tts_text": "Number three, Lalibela, eleven Ethiopian churches chiseled deep beneath solid volcanic bedrock.",
                    "visual_query": "Church of Saint George Lalibela Ethiopia",
                    "subject_type": "drone",
                    "forbidden_terms": ["watercolor", "sketch", "cartoon"],
                },
                {
                    "rank": 2,
                    "label": "Abu Simbel",
                    "caption_text": "Number two, Abu Simbel — colossal Egyptian temples cut directly into Nubian sandstone cliffs.",
                    "tts_text": "Number two, Abu Simbel, colossal Egyptian temples cut directly into Nubian sandstone cliffs.",
                    "visual_query": "Abu Simbel Great Temple Egypt",
                    "subject_type": "real_photo",
                    "forbidden_terms": ["watercolor", "sketch", "cartoon"],
                },
                {
                    "rank": 1,
                    "label": "Petra",
                    "caption_text": "Number one, Petra's Al-Khazneh — a glowing rose-red treasury sculpted into desert canyon rock.",
                    "tts_text": "Number one, Petra's Al Khazneh, a glowing rose-red treasury sculpted into desert canyon rock.",
                    "visual_query": "Petra Al-Khazneh Jordan canyon",
                    "subject_type": "real_photo",
                    "forbidden_terms": ["watercolor", "sketch", "cartoon"],
                },
            ],
            "cta": {
                "caption_text": "Which carved wonder surprised you most?",
                "tts_text": "Which carved wonder surprised you most?",
                "comment_question": "Which carved wonder would you explore first?",
            },
        },
        topic or "5 Cities Carved Straight Into Living Rock",
        strict=False,
    )


def _wrap_text_lines(text: str, max_chars: int = 32, max_lines: int = 3) -> list[str]:
    """Word-wrap text cleanly with balanced line splits so centered boxes never orphan 1 short word."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]
    words = clean.split()
    # Balanced 2-line split when the text fits comfortably across 2 lines
    if max_lines >= 2 and len(clean) <= max_chars * 2 - 2 and len(words) >= 2:
        best_idx = 1
        best_diff = 10**9
        for i in range(1, len(words)):
            l1 = " ".join(words[:i])
            l2 = " ".join(words[i:])
            if len(l1) <= max_chars and len(l2) <= max_chars:
                diff = abs(len(l1) - len(l2))
                if diff < best_diff:
                    best_diff = diff
                    best_idx = i
        l1 = " ".join(words[:best_idx])
        l2 = " ".join(words[best_idx:])
        if len(l1) <= max_chars and len(l2) <= max_chars:
            return [l1, l2]

    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        if len(cur) + 1 + len(w) <= max_chars:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
            if len(lines) >= max_lines:
                break
    if len(lines) < max_lines:
        lines.append(cur)
    return lines[:max_lines]


def _pick_dejavu_font(bold: bool = True) -> str:
    candidates = (
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
        if bold
        else ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
    )
    for path in candidates:
        if Path(path).is_file():
            return path
    return candidates[0]


def _build_safe_zone_drawtext_filters(
    text_dir: Path,
    card_type: str,
    width: int,
    height: int,
    duration_sec: float,
    title: str = "",
    rank: int = 0,
    total_items: int = 5,
    fact: str = "",
    subline: str = "",
    prefix: str = "card",
    text_hide_at: float | None = None,
) -> str:
    """Build exact FFmpeg `drawtext` filters strictly inside YouTube Shorts safe zone (1080x1920):
      - All text strictly within y=450..1200 (never above y=400, never below y=1250).
      - Rank Number (#5, #4, ...): x=(w-text_w)/2:y=780
      - Main Item Title: x=(w-text_w)/2:y=880
      - Description Text: x=(w-text_w)/2:y=980
      - Every line gets a dark semi-transparent box: box=1:boxcolor=black@0.5:boxborderw=15
      - When `text_hide_at` is set, ALL text smoothly fades out right after the voiceover finishes
        so viewers get ~2.0 seconds of unobstructed visual viewing time.
    """
    text_dir.mkdir(parents=True, exist_ok=True)
    font_bold = _escape_ffmpeg_filter_path(Path(_pick_dejavu_font(bold=True)))
    font_reg = _escape_ffmpeg_filter_path(Path(_pick_dejavu_font(bold=False)))
    filters: list[str] = []
    safe_dur = max(1.0, float(duration_sec))
    counter = 0

    def _add_line(
        content: str,
        y_px: int,
        fontsize: int,
        fontcolor: str,
        bold: bool = True,
        fade_in_start: float = 0.0,
        fade_in_dur: float = 0.35,
    ) -> None:
        nonlocal counter
        clean_line = re.sub(r"[\r\n]+", " ", str(content or "")).strip()
        if not clean_line:
            return
        # Hard guard: NEVER allow text outside safe zone [450, 1185]
        safe_y = max(450, min(1185, int(y_px)))
        counter += 1
        tf = text_dir / f"{prefix}_{counter:02d}.txt"
        tf.write_text(clean_line, encoding="utf-8")
        tf_esc = _escape_ffmpeg_filter_path(tf)
        font_esc = font_bold if bold else font_reg
        st = max(0.0, round(fade_in_start, 3))
        fd = max(0.15, round(fade_in_dur, 3))
        fade_out_dur = 0.30
        if text_hide_at is not None:
            hide_end = min(safe_dur, max(st + fd + fade_out_dur, round(float(text_hide_at), 3)))
            fade_out_st = max(st + fd + 0.05, round(hide_end - fade_out_dur, 3))
            alpha_expr = (
                f"if(lt(t,{st:.3f}),0,"
                f"if(lt(t,{st + fd:.3f}),(t-{st:.3f})/{fd:.3f},"
                f"if(lt(t,{fade_out_st:.3f}),1,"
                f"if(lt(t,{hide_end:.3f}),max(0,({hide_end:.3f}-t)/{fade_out_dur:.3f}),0))))"
            )
        else:
            fade_out_st = max(st + fd + 0.1, round(safe_dur - 0.25, 3))
            alpha_expr = (
                f"if(lt(t,{st:.3f}),0,"
                f"if(lt(t,{st + fd:.3f}),(t-{st:.3f})/{fd:.3f},"
                f"if(gt(t,{fade_out_st:.3f}),max(0,({safe_dur:.3f}-t)/0.25),1)))"
            )
        # Subtle animated slide-in (glides up 18px over first 0.25s) while staying inside safe zone [450, 1185]
        y_anim = f"min(1185,max(450,{safe_y}+round(18*max(0,1-max(0,t-{st:.3f})/0.25))))"
        filters.append(
            f"drawtext=fontfile='{font_esc}':textfile='{tf_esc}':expansion=none:"
            f"fontsize={fontsize}:fontcolor={fontcolor}:"
            f"x=(w-text_w)/2:y='{y_anim}':"
            f"box=1:boxcolor=black@0.5:boxborderw=15:"
            f"alpha='{alpha_expr}'"
        )

    if card_type == "intro":
        # Opening topic banner ONLY (never persistent behind items #5-#1!)
        _add_line(f"TOP {total_items}", y_px=450, fontsize=44, fontcolor="0xFACC15", bold=True, fade_in_start=0.0, fade_in_dur=0.22)
        intro_lines = [ln.strip() for ln in str(title or "").splitlines() if ln.strip()]
        if len(intro_lines) == 1:
            intro_lines = _wrap_text_lines(intro_lines[0], max_chars=22, max_lines=2)
        for i, ln in enumerate(intro_lines[:2]):
            _add_line(ln.upper(), y_px=820 + i * 90, fontsize=46 if len(ln) > 20 else 54, fontcolor="white", bold=True, fade_in_start=0.06, fade_in_dur=0.28)
    elif card_type == "item_title":
        # Pure black-screen place name card shown BEFORE the video/image of the place
        _add_line(f"#{rank}", y_px=760, fontsize=74, fontcolor="0xFACC15", bold=True, fade_in_start=0.0, fade_in_dur=0.20)
        title_upper = re.sub(r"\s+", " ", str(title or "")).strip().upper()
        title_lines = _wrap_text_lines(title_upper, max_chars=18, max_lines=2)
        title_size = 46 if max((len(x) for x in title_lines), default=0) > 16 else 56
        for i, ln in enumerate(title_lines):
            _add_line(ln, y_px=875 + i * 82, fontsize=title_size, fontcolor="white", bold=True, fade_in_start=0.06, fade_in_dur=0.22)
    elif card_type == "item_info":
        # Video/image card: NO rank, NO place name, NO topic banner — ONLY brief info text that disappears at 3.5s!
        fact_lines = _wrap_text_lines(fact, max_chars=34, max_lines=3)
        start_y = 1000 if len(fact_lines) <= 2 else 960
        for i, ln in enumerate(fact_lines):
            _add_line(ln, y_px=start_y + i * 62, fontsize=32, fontcolor="0xF8FAFC", bold=False, fade_in_start=0.0, fade_in_dur=0.22)
    elif card_type == "item":
        # Legacy combined card mode (kept for compatibility)
        _add_line(f"#{rank}", y_px=780, fontsize=64, fontcolor="0xFACC15", bold=True, fade_in_start=0.05, fade_in_dur=0.28)
        title_upper = re.sub(r"\s+", " ", str(title or "")).strip().upper()
        title_size = 38 if len(title_upper) > 22 else (44 if len(title_upper) > 17 else 52)
        _add_line(title_upper, y_px=880, fontsize=title_size, fontcolor="white", bold=True, fade_in_start=0.12, fade_in_dur=0.32)
        fact_lines = _wrap_text_lines(fact, max_chars=34, max_lines=3)
        for i, ln in enumerate(fact_lines):
            _add_line(ln, y_px=980 + i * 62, fontsize=30, fontcolor="0xF8FAFC", bold=False, fade_in_start=0.22, fade_in_dur=0.35)
    else:  # Dedicated CTA end-card beat (zero collision with last item caption)
        _add_line("FOLLOW FOR MORE", y_px=820, fontsize=58, fontcolor="white", bold=True, fade_in_start=0.05, fade_in_dur=0.25)
        prompt_lines = _wrap_text_lines(subline, max_chars=26, max_lines=3)
        for i, ln in enumerate(prompt_lines):
            _add_line(ln, y_px=940 + i * 62, fontsize=34, fontcolor="0xFACC15", bold=True, fade_in_start=0.18, fade_in_dur=0.30)

    return ",".join(filters)


def _render_black_title_card(
    drawtext_filter: str,
    duration_sec: float,
    out_mp4: Path,
    width: int,
    height: int,
) -> None:
    """Render a pure solid black 1080x1920@30fps card matching the H.264/AAC codec params for fast -c:v copy concat."""
    safe_dur = max(0.8, round(duration_sec, 3))
    fade_out_st = max(0.15, safe_dur - 0.22)
    v_chain = (
        f"[0:v]{drawtext_filter},"
        f"fade=t=in:st=0:d=0.18,fade=t=out:st={fade_out_st:.3f}:d=0.20,"
        f"setsar=1,format=yuv420p[vout]"
    )
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r={FPS}:d={safe_dur:.3f}",
        "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={safe_dur:.3f}",
        "-filter_complex", f"{v_chain};[1:a]atrim=0:{safe_dur:.3f},asetpts=PTS-STARTPTS[aout]",
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-t", f"{safe_dur:.3f}",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, timeout=60)


def _probe_visual_dimensions(media_path: Path) -> tuple[int, int]:
    """Return (width, height) of an image or video via ffprobe, or (0, 0) if unavailable."""
    try:
        res = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height",
                "-of", "csv=p=0:s=x",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        raw = (res.stdout or "").strip().splitlines()
        if res.returncode == 0 and raw and "x" in raw[0]:
            w_s, h_s = raw[0].split("x", 1)
            return int(w_s.strip()), int(h_s.strip())
    except Exception:
        pass
    return 0, 0


def _is_currency_context(text: str) -> bool:
    norm = re.sub(r"[^a-z0-9]+", " ", (text or "").lower())
    return bool(
        re.search(
            r"\b(currency|currencies|banknote|banknotes|money|coin|coins|dollar|franc|yen|euro|peso|rupee|pound|krone|rand|dirham|dinar|riyal|ruble|yuan|forint|ringgit|baht|won)\b",
            norm,
        )
    )


def _extract_qa_frame_jpeg(media_path: Path, is_video: bool, out_jpg: Path) -> Path | None:
    """Extract a crisp representative JPEG frame (max 768px) from a video or image for QA inspection."""
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
    if is_video:
        dur = probe_stream_duration(media_path, "v:0")
        seek_sec = max(0.2, min(dur * 0.4, max(0.2, dur - 0.3))) if dur > 0.6 else 0.0
        if seek_sec > 0.0:
            cmd.extend(["-ss", f"{seek_sec:.3f}"])
    cmd.extend([
        "-i", str(media_path),
        "-frames:v", "1",
        "-vf", "scale='min(768,iw)':-2",
        "-q:v", "4",
        str(out_jpg),
    ])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if res.returncode == 0 and out_jpg.is_file() and out_jpg.stat().st_size > 200:
            return out_jpg
    except Exception:
        pass
    return None


def _check_frame_has_real_detail(frame_path: Path) -> tuple[bool, str]:
    """Reject solid, blank, flat-color (e.g. plain red backdrop), or smooth-gradient filler frames."""
    import math

    side = 96
    try:
        res = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                "-i", str(frame_path),
                "-frames:v", "1",
                "-vf", f"scale={side}:{side}",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
            ],
            capture_output=True,
            timeout=10,
        )
        raw = res.stdout or b""
    except Exception:
        return True, "pixel_check_skipped"
    expected = side * side * 3
    if res.returncode != 0 or len(raw) < expected:
        return False, "unreadable or corrupt visual frame"

    pixels = side * side
    sum_c = [0, 0, 0]
    sum_sq = [0, 0, 0]
    buckets: dict[int, int] = {}
    for i in range(0, expected, 3):
        r, g, b = raw[i], raw[i + 1], raw[i + 2]
        sum_c[0] += r
        sum_c[1] += g
        sum_c[2] += b
        sum_sq[0] += r * r
        sum_sq[1] += g * g
        sum_sq[2] += b * b
        key = ((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4)
        buckets[key] = buckets.get(key, 0) + 1

    stds = []
    for c in range(3):
        mean = sum_c[c] / pixels
        var = max(0.0, (sum_sq[c] / pixels) - (mean * mean))
        stds.append(math.sqrt(var))
    max_std = max(stds)

    edge_sum = 0
    edge_cnt = 0
    row_bytes = side * 3
    for y in range(side - 1):
        base = y * row_bytes
        for x in range(side - 1):
            idx = base + x * 3
            r, g, b = raw[idx], raw[idx + 1], raw[idx + 2]
            rn, gn, bn = raw[idx + 3], raw[idx + 4], raw[idx + 5]
            rd, gd, bd = raw[idx + row_bytes], raw[idx + row_bytes + 1], raw[idx + row_bytes + 2]
            edge_sum += abs(r - rn) + abs(g - gn) + abs(b - bn) + abs(r - rd) + abs(g - gd) + abs(b - bd)
            edge_cnt += 6
    mean_edge = edge_sum / max(1, edge_cnt)

    top_counts = sorted(buckets.values(), reverse=True)
    top1_ratio = top_counts[0] / pixels if top_counts else 1.0
    top2_ratio = sum(top_counts[:2]) / pixels if top_counts else 1.0

    if max_std < 18.0 and mean_edge < 4.5:
        return False, f"solid/blank background (std={max_std:.1f}, detail={mean_edge:.1f})"
    if top1_ratio >= 0.85 and mean_edge < 7.0:
        return False, f"dominant single-color background ({top1_ratio*100:.0f}%, detail={mean_edge:.1f})"
    if top2_ratio >= 0.94 and mean_edge < 5.0:
        return False, f"near-solid two-tone background ({top2_ratio*100:.0f}%, detail={mean_edge:.1f})"
    if mean_edge < 2.2:
        return False, f"flat/low-detail filler frame (detail={mean_edge:.1f})"
    return True, f"detail_ok(std={max_std:.1f},edge={mean_edge:.1f})"


def _verify_visual_with_gemini_vision(
    frame_path: Path,
    subject: str,
    topic_context: str,
    caption_hint: str,
    client: Any,
) -> tuple[bool, str]:
    """Ask Gemini Vision whether the actual pixels clearly show `subject` (no red/blank/wrong background)."""
    from google.genai import types

    img_bytes = frame_path.read_bytes()
    extra_currency = (
        "\nThis is a CURRENCY video: the actual physical banknote or coin MUST be clearly visible in the frame. "
        "A red/colored background, country flag, city building, landscape, or person without currency MUST return ok=false."
        if _is_currency_context(f"{subject} {topic_context}")
        else ""
    )
    prompt = (
        f"You are a strict visual QA editor for a YouTube Short titled \"{topic_context}\".\n"
        f"Does this image CLEARLY show the real-world subject \"{subject}\" ({caption_hint}) as the main visible subject?{extra_currency}\n"
        "Return STRICTLY JSON: {\"ok\": true or false, \"reason\": \"5-10 word reason\"}.\n"
        "Return ok=false if it is: a solid/plain/red/gradient/abstract background, a blank or blurry frame, "
        "a wrong subject, a generic flag/map/chart/icon/logo, an empty scene without the subject, "
        "a text-only slide, heavily watermarked stock, or a cartoon/sketch/costume."
    )
    contents = [
        types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"),
        prompt,
    ]
    fast_cfg, plain_cfg = _build_fast_json_config(types, max_output_tokens=160)
    models = _gemini_models()
    for model_name in models[:2]:
        for cfg in (fast_cfg, plain_cfg):
            try:
                resp = _generate_content_with_timeout(
                    client,
                    model_name,
                    contents,
                    cfg,
                    timeout_sec=14.0,
                    label="vision-qa",
                )
                verdict = _parse_json_object(resp.text or "")
                if "ok" in verdict:
                    ok = bool(verdict.get("ok"))
                    reason = re.sub(r"\s+", " ", str(verdict.get("reason") or ("verified" if ok else "off-topic"))).strip()[:70]
                    return ok, reason
                break
            except Exception as exc:
                err_low = str(exc).lower()
                if cfg is not plain_cfg and ("thinking" in err_low or ("invalid_argument" in err_low and "400" in err_low)):
                    continue
                break
    return True, "vision_qa_unavailable_fallback_pixel_ok"


def _make_visual_verifier(
    subject: str,
    topic_context: str,
    caption_hint: str,
    api_key: str,
) -> Any:
    """Create a strict visual QA callback combining instant pixel checks + Gemini Vision verification."""
    client: Any = None
    if api_key:
        try:
            client = _make_genai_client(api_key, timeout_ms=20000)
        except Exception:
            client = None

    def _verify(candidate: dict[str, Any]) -> tuple[bool, str]:
        media_path = Path(str(candidate.get("path") or ""))
        if not media_path.is_file():
            return False, "missing downloaded file"
        is_video = candidate.get("media_type") == "video"
        with tempfile.TemporaryDirectory(prefix="yt_vqa_") as td:
            frame_jpg = _extract_qa_frame_jpeg(media_path, is_video, Path(td) / "frame.jpg")
            if frame_jpg is None:
                return False, "could not extract readable visual frame"
            px_ok, px_reason = _check_frame_has_real_detail(frame_jpg)
            if not px_ok:
                return False, px_reason
            if client is not None:
                v_ok, v_reason = _verify_visual_with_gemini_vision(
                    frame_jpg, subject, topic_context, caption_hint, client
                )
                return v_ok, v_reason
            return True, px_reason

    return _verify


def _render_listicle_visual_card(
    media: dict[str, Any],
    drawtext_filter: str,
    card_type: str,
    duration_sec: float,
    out_mp4: Path,
    width: int,
    height: int,
    card_index: int,
    preserve_full_frame: bool = False,
) -> bool:
    """Render one 1080x1920@30fps visual card keeping original HD visuals bright & crisp (zoompan for images).
    Automatically frames wide landscape visuals (like banknotes!) fully on pure black instead of cropping off 70%.
    Returns True if the rendered card carries real source video audio."""
    safe_dur = max(1.0, round(duration_sec, 3))
    frames = max(30, int(round(safe_dur * FPS)))
    media_path = Path(media["path"])
    is_video = media.get("media_type") == "video"
    keep_source_audio = is_video and _has_audio_stream(media_path)

    src_w, src_h = _probe_visual_dimensions(media_path)
    src_ratio = (src_w / src_h) if (src_w > 0 and src_h > 0) else 0.0
    wide_threshold = 1.15 if preserve_full_frame else 1.35
    fit_inside_black = src_ratio > wide_threshold

    fade_out_st = max(0.2, safe_dur - 0.25)
    # No dark/blurred full-screen scrim! Crisp HD visuals + box=1:boxcolor=black@0.5:boxborderw=15 text boxes.
    polish = (
        f"eq=contrast=1.04:saturation=1.06,"
        f"{drawtext_filter},"
        f"fade=t=in:st=0:d=0.20,fade=t=out:st={fade_out_st:.3f}:d=0.22,"
        f"setsar=1,format=yuv420p"
    )

    if is_video:
        # Guard against corrupted/0-frame downloads causing -stream_loop -1 to spin forever
        inputs = ["-stream_loop", "-1", "-i", str(media_path)]
        if fit_inside_black:
            geom = (
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black"
            )
        else:
            geom = (
                f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height}"
            )
        v_chain = (
            f"[0:v]{geom},fps={FPS},trim=0:{safe_dur:.3f},setpts=PTS-STARTPTS,"
            f"{polish}[vout]"
        )
    else:
        up_w, up_h = int(width * 1.5), int(height * 1.5)
        zoom_step = 0.10 / max(1, frames)
        if card_index % 2 == 0:
            z_expr = f"min(zoom+{zoom_step:.6f},1.12)"
        else:
            z_expr = f"if(eq(on,1),1.12,max(1.0,zoom-{zoom_step:.6f}))"
        inputs = ["-loop", "1", "-i", str(media_path)]
        if fit_inside_black:
            geom = (
                f"scale={up_w}:{up_h}:force_original_aspect_ratio=decrease,"
                f"pad={up_w}:{up_h}:(ow-iw)/2:(oh-ih)/2:color=black"
            )
        else:
            geom = (
                f"scale={up_w}:{up_h}:force_original_aspect_ratio=increase,"
                f"crop={up_w}:{up_h}"
            )
        v_chain = (
            f"[0:v]{geom},"
            f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={FPS},"
            f"trim=0:{safe_dur:.3f},setpts=PTS-STARTPTS,{polish}[vout]"
        )

    # Always write a uniform stereo audio track: real source video audio if present, else silence
    if keep_source_audio:
        a_chain = (
            f"[0:a]aresample=48000:async=1:first_pts=0,"
            f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"atrim=0:{safe_dur:.3f},asetpts=PTS-STARTPTS,"
            f"volume=0.88,afade=t=in:st=0:d=0.18,afade=t=out:st={max(0.15, safe_dur - 0.25):.3f}:d=0.25,"
            f"apad=whole_dur={safe_dur:.3f},atrim=0:{safe_dur:.3f}[aout]"
        )
        cmd = [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", f"{v_chain};{a_chain}",
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-t", f"{safe_dur:.3f}",
            str(out_mp4),
        ]
    else:
        cmd = [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={safe_dur:.3f}",
            "-filter_complex", f"{v_chain};[1:a]atrim=0:{safe_dur:.3f},asetpts=PTS-STARTPTS[aout]",
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-t", f"{safe_dur:.3f}",
            str(out_mp4),
        ]
    subprocess.run(cmd, check=True, timeout=120)
    return keep_source_audio


def _fit_short_beat_to_slot(src_wav: Path, out_wav: Path, target_slot_sec: float) -> tuple[float, float]:
    """Fit a trimmed Kokoro Short beat cleanly inside its card slot using gentle atempo (max 1.25x).

    Returns (fitted_audio_dur_sec, final_card_dur_sec) so speech is never clipped mid-word.
    """
    raw_dur = probe_stream_duration(src_wav, "a:0")
    safe_slot = max(1.0, float(target_slot_sec))
    max_speech_sec = max(0.8, safe_slot - 0.18)
    if raw_dur <= 0.0:
        raise RuntimeError(f"Short voiceover beat is empty: {src_wav}")

    if raw_dur <= max_speech_sec:
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(src_wav),
                "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le",
                str(out_wav),
            ],
            check=True,
            timeout=30,
        )
        return raw_dur, round(safe_slot, 3)

    ratio = min(1.25, raw_dur / max_speech_sec)
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src_wav),
            "-af", f"atempo={ratio:.4f}",
            "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le",
            str(out_wav),
        ],
        check=True,
        timeout=30,
    )
    fitted_dur = probe_stream_duration(out_wav, "a:0") or (raw_dur / ratio)
    final_card_dur = round(max(safe_slot, fitted_dur + 0.18), 3)
    return fitted_dur, final_card_dur


def _build_aligned_short_voiceover_track(
    beat_events: list[tuple[float, Path]],
    total_dur: float,
    out_raw_wav: Path,
    out_mastered_wav: Path,
) -> float:
    """Place each trimmed Short beat at its exact card timestamp, then apply the studio vocal chain."""
    safe_total = max(1.0, round(total_dur, 3))
    inputs: list[str] = ["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=mono:d={safe_total:.3f}"]
    parts: list[str] = ["[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=mono[bed]"]
    mix_labels: list[str] = ["[bed]"]
    for idx, (start_sec, beat_wav) in enumerate(beat_events, start=1):
        if not beat_wav.is_file():
            continue
        delay_ms = max(0, int(round(start_sec * 1000)))
        inputs.extend(["-i", str(beat_wav)])
        lbl = f"b{idx}"
        parts.append(
            f"[{idx}:a]aresample=48000:async=1:first_pts=0,"
            f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=mono,"
            f"adelay={delay_ms}|{delay_ms},"
            f"apad=whole_dur={safe_total:.3f},atrim=0:{safe_total:.3f},asetpts=PTS-STARTPTS[{lbl}]"
        )
        mix_labels.append(f"[{lbl}]")

    parts.append(
        f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=0:normalize=0,"
        f"atrim=0:{safe_total:.3f},asetpts=PTS-STARTPTS[vo_raw]"
    )
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", ";".join(parts),
            "-map", "[vo_raw]",
            "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le",
            str(out_raw_wav),
        ],
        check=True,
        timeout=90,
    )
    apply_studio_vocal_chain(out_raw_wav, out_mastered_wav)
    return probe_stream_duration(out_mastered_wav, "a:0") or safe_total


def _mux_segments_with_premixed_audio(
    segments: list[Path],
    bgm_path: Path | None,
    sfx_events: list[tuple[float, Path]],
    total_dur: float,
    out_mp4: Path,
    *,
    sfx_cutoff_sec: float | None = None,
    sfx_vol: float = 0.20,
    clip_gain: float = 0.22,
    mastered_voice_wav: Path | None = None,
    bgm_db: int = LONGFORM_BGM_DB,
    audio_windows: list[tuple[float, float]] | None = None,
    fade_in_sec: float = 0.45,
    fade_out_sec: float = 1.20,
    fallback_crf: int = 21,
    mux_timeout_sec: int = 180,
) -> None:
    """Fast, deadlock-free final mux:
    1. Render sidechain-ducked BGM alone (bounded `-t` on looped MP3, NO `asplit` inside `amix`).
    2. Mix clip audio bed + mastered Kokoro voiceover + ducked BGM + Wikimedia SFX into a clean WAV.
    3. Concatenate identically-encoded H.264 segments with `-c:v copy` (10-30x faster than re-encoding).
    """
    if not segments:
        raise ValueError("No segments to concatenate.")
    safe_total = max(1.0, round(total_dur, 3))
    sfx_cutoff = round(sfx_cutoff_sec, 3) if sfx_cutoff_sec is not None else round(safe_total - 0.15, 3)
    has_voice = bool(mastered_voice_wav and mastered_voice_wav.is_file() and mastered_voice_wav.stat().st_size > 1000)
    clamped_bgm_db = max(-26, min(-22, int(bgm_db)))
    fade_out_st = max(0.3, safe_total - fade_out_sec)
    bgm_read_cap = round(safe_total + 1.0, 3)

    with tempfile.TemporaryDirectory(prefix="yt_mux_") as mux_tmp:
        mdir = Path(mux_tmp)
        list_file = mdir / "segments.txt"
        with list_file.open("w", encoding="utf-8") as fh:
            for seg in segments:
                esc = str(seg.resolve()).replace("'", "'\\''")
                fh.write(f"file '{esc}'\n")

        # Step 1: Extract concatenated clip audio bed cleanly to WAV (never stalls on video frames)
        clipbed_wav = mdir / "clipbed.wav"
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(list_file),
                "-vn",
                "-af", (
                    f"aresample=48000:async=1:first_pts=0,"
                    f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                    f"volume={clip_gain if has_voice else 1.0},apad=whole_dur={safe_total:.3f},atrim=0:{safe_total:.3f},asetpts=PTS-STARTPTS"
                ),
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                str(clipbed_wav),
            ],
            check=True,
            timeout=90,
        )

        # Step 2: Render BGM track alone (with bounded -t and optional standalone sidechaincompress)
        bgm_ready_wav = mdir / "bgm_ready.wav"
        bgm_inputs: list[str]
        if bgm_path and bgm_path.is_file():
            bgm_inputs = ["-stream_loop", "-1", "-t", f"{bgm_read_cap:.3f}", "-i", str(bgm_path)]
            bgm_level_filter = f"volume={clamped_bgm_db}dB" if has_voice else (
                f"volume='if({'+'.join(f'between(t,{s:.3f},{e:.3f})' for s, e in audio_windows)},0.32,0.82)':eval=frame"
                if audio_windows else "volume=0.82"
            )
        else:
            bgm_inputs = ["-f", "lavfi", "-t", f"{safe_total:.3f}", "-i", f"sine=frequency=98:duration={safe_total:.3f}"]
            bgm_level_filter = f"volume={clamped_bgm_db}dB" if has_voice else "volume=0.06"

        if has_voice:
            # Separate voice input for sidechain key — avoids FFmpeg asplit+sidechaincompress+amix deadlock!
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                    *bgm_inputs,
                    "-i", str(mastered_voice_wav),
                    "-filter_complex", (
                        f"[0:a]aresample=48000:async=1:first_pts=0,"
                        f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                        f"apad=whole_dur={safe_total:.3f},atrim=0:{safe_total:.3f},asetpts=PTS-STARTPTS,"
                        f"{bgm_level_filter},afade=t=in:st=0:d={fade_in_sec:.2f},afade=t=out:st={fade_out_st:.3f}:d={fade_out_sec:.2f}[bgm_raw];"
                        f"[1:a]aresample=48000:async=1:first_pts=0,"
                        f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                        f"apad=whole_dur={safe_total:.3f},atrim=0:{safe_total:.3f},asetpts=PTS-STARTPTS[vo_key];"
                        f"[bgm_raw][vo_key]sidechaincompress=threshold=0.03:ratio=4:attack=25:release=320:makeup=1,"
                        f"atrim=0:{safe_total:.3f},asetpts=PTS-STARTPTS[bgm_out]"
                    ),
                    "-map", "[bgm_out]",
                    "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                    str(bgm_ready_wav),
                ],
                check=True,
                timeout=90,
            )
        else:
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                    *bgm_inputs,
                    "-af", (
                        f"aresample=48000:async=1:first_pts=0,"
                        f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                        f"apad=whole_dur={safe_total:.3f},atrim=0:{safe_total:.3f},asetpts=PTS-STARTPTS,"
                        f"{bgm_level_filter},afade=t=in:st=0:d={fade_in_sec:.2f},afade=t=out:st={fade_out_st:.3f}:d={fade_out_sec:.2f}"
                    ),
                    "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                    str(bgm_ready_wav),
                ],
                check=True,
                timeout=90,
            )

        # Step 3: Mix clip bed + ducked BGM + mastered voiceover + SFX cleanly to a single WAV
        mix_inputs: list[str] = ["-i", str(clipbed_wav), "-i", str(bgm_ready_wav)]
        mix_parts: list[str] = [
            f"[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[bed]",
            f"[1:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[bgm]",
        ]
        mix_labels: list[str] = ["[bed]", "[bgm]"]
        next_idx = 2
        if has_voice:
            mix_inputs.extend(["-i", str(mastered_voice_wav)])
            mix_parts.append(
                f"[{next_idx}:a]aresample=48000:async=1:first_pts=0,"
                f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"apad=whole_dur={safe_total:.3f},atrim=0:{safe_total:.3f},asetpts=PTS-STARTPTS[vo]"
            )
            mix_labels.append("[vo]")
            next_idx += 1

        for s_i, (start_sec, sfx_file) in enumerate(sfx_events):
            if not sfx_file.is_file() or start_sec >= sfx_cutoff - 0.15:
                continue
            max_sfx_len = round(min(2.0, max(0.2, sfx_cutoff - start_sec - 0.05)), 3)
            delay_ms = max(0, int(round(start_sec * 1000)))
            mix_inputs.extend(["-i", str(sfx_file)])
            lbl = f"sfx{s_i}"
            mix_parts.append(
                f"[{next_idx}:a]aresample=48000:async=1:first_pts=0,"
                f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"atrim=0:{max_sfx_len:.3f},asetpts=PTS-STARTPTS,volume={sfx_vol:.2f},adelay={delay_ms}|{delay_ms},"
                f"apad=whole_dur={safe_total:.3f},atrim=0:{safe_total:.3f}[{lbl}]"
            )
            mix_labels.append(f"[{lbl}]")
            next_idx += 1

        final_norm = "alimiter=limit=0.95" if has_voice else "loudnorm=I=-16:TP=-1.5:LRA=11"
        mix_parts.append(
            f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=0:normalize=0,"
            f"{final_norm},atrim=0:{safe_total:.3f},asetpts=PTS-STARTPTS[aout]"
        )
        final_audio_wav = mdir / "final_mix.wav"
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                *mix_inputs,
                "-filter_complex", ";".join(mix_parts),
                "-map", "[aout]",
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                str(final_audio_wav),
            ],
            check=True,
            timeout=90,
        )

        # Step 4: Stream-copy identically encoded video segments + encode final audio track (fast!)
        copy_cmd = [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(list_file),
            "-i", str(final_audio_wav),
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-t", f"{safe_total:.3f}",
            "-movflags", "+faststart",
            str(out_mp4),
        ]
        try:
            subprocess.run(copy_cmd, check=True, timeout=min(90, mux_timeout_sec))
        except Exception as copy_exc:
            log(f"  [mux] stream copy fallback to superfast re-encode ({str(copy_exc)[:80]})")
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "concat", "-safe", "0", "-i", str(list_file),
                    "-i", str(final_audio_wav),
                    "-map", "0:v:0", "-map", "1:a:0",
                    "-c:v", "libx264", "-preset", "superfast", "-crf", str(fallback_crf), "-pix_fmt", "yuv420p", "-r", str(FPS),
                    "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                    "-t", f"{safe_total:.3f}",
                    "-movflags", "+faststart",
                    str(out_mp4),
                ],
                check=True,
                timeout=mux_timeout_sec,
            )


def _mux_visual_short_with_bgm_and_sfx(
    segments: list[Path],
    bgm_path: Path | None,
    sfx_events: list[tuple[float, Path]],
    audio_windows: list[tuple[float, float]],
    total_dur: float,
    out_mp4: Path,
    outro_start_sec: float | None = None,
    mastered_voice_wav: Path | None = None,
    bgm_db: int = LONGFORM_BGM_DB,
) -> None:
    """Concatenate Short cards with studio-mastered Kokoro voiceover, -24 dB sidechain-ducked BGM, real clip audio, and zero post-outro SFX."""
    has_voice = bool(mastered_voice_wav and mastered_voice_wav.is_file() and mastered_voice_wav.stat().st_size > 1000)
    _mux_segments_with_premixed_audio(
        segments=segments,
        bgm_path=bgm_path,
        sfx_events=sfx_events,
        total_dur=total_dur,
        out_mp4=out_mp4,
        sfx_cutoff_sec=outro_start_sec,
        sfx_vol=0.20 if has_voice else 0.28,
        clip_gain=0.22 if has_voice else 1.0,
        mastered_voice_wav=mastered_voice_wav,
        bgm_db=bgm_db,
        audio_windows=audio_windows,
        fade_in_sec=0.45,
        fade_out_sec=1.20,
        fallback_crf=20,
        mux_timeout_sec=180,
    )


def _generate_fallback_backdrop(out_png: Path, width: int, height: int, scene_index: int) -> dict[str, Any]:
    """Generate a rich dark slate visual backdrop via FFmpeg if every online media source is unreachable."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    palettes = (
        ("0x0f172a", "0x1e3a5f"),
        ("0x111827", "0x312e81"),
        ("0x0c1b2a", "0x134e4a"),
        ("0x1c1917", "0x7c2d12"),
        ("0x172554", "0x1e1b4b"),
    )
    c1, c2 = palettes[scene_index % len(palettes)]
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={c1}:s={width}x{height}:d=1",
            "-vf", f"drawbox=x=0:y={height // 3}:w={width}:h={height // 3}:color={c2}@0.55:t=fill,gblur=sigma=80",
            "-frames:v", "1", str(out_png),
        ],
        check=True,
        timeout=30,
    )
    return {"path": str(out_png), "media_type": "image", "source": "fallback_bg", "url": ""}





def _write_ass_subtitles(
    ass_path: Path,
    cues: list[tuple[float, float, str]],
    on_screen_text: str,
    width: int,
    height: int,
    is_short: bool,
) -> None:
    """Write crisp ASS subtitles clamped strictly to the scene's verified voiceover cues."""
    font_size = 64 if is_short else 48
    margin_v = 680 if is_short else 95
    highlight_size = 54 if is_short else 40
    highlight_y = 220 if is_short else 82

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,DejaVu Sans,{font_size},&H00FFFFFF,&H0000FFFF,&H00000000,&H99000000,-1,0,0,0,100,100,0,0,1,4,2,2,64,64,{margin_v},1
Style: Tag,DejaVu Sans,{highlight_size},&H0000E5FF,&H0000E5FF,&H00000000,&HAA000000,-1,0,0,0,100,100,1,0,1,3,2,8,60,60,{highlight_y},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    if on_screen_text and cues:
        end_tag = max(cues[-1][1], 0.5)
        lines.append(
            f"Dialogue: 1,{_format_ass_time(0.0)},{_format_ass_time(end_tag)},Tag,,0,0,0,,{_escape_ass(on_screen_text.upper())}\n"
        )
    for start, end, txt in cues:
        if end > start + 0.05 and txt.strip():
            lines.append(
                f"Dialogue: 0,{_format_ass_time(start)},{_format_ass_time(end)},Cap,,0,0,0,,{_escape_ass(txt)}\n"
            )
    ass_path.write_text("".join(lines), encoding="utf-8")


def _escape_ffmpeg_filter_path(path: Path) -> str:
    return str(path.resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _render_scene_segment(
    media: dict[str, Any],
    voice_mp3: Path,
    sfx_path: Path | None,
    cues: list[tuple[float, float, str]],
    on_screen_text: str,
    duration_sec: float,
    out_mp4: Path,
    width: int,
    height: int,
    is_short: bool,
    scene_index: int,
    work_dir: Path,
) -> None:
    """Render one scene with verified full-length voiceover, synced clamped captions, and subtle SFX."""
    safe_dur = max(0.8, round(duration_sec, 3))
    ass_path = work_dir / f"scene_{scene_index:03d}.ass"
    _write_ass_subtitles(ass_path, clamp_cues_to_audio_duration(cues, safe_dur), on_screen_text, width, height, is_short)
    ass_escaped = _escape_ffmpeg_filter_path(ass_path)

    media_path = Path(media["path"])
    is_video = media.get("media_type") == "video"
    frames = max(24, int(round(safe_dur * FPS)))

    if is_video:
        inputs = ["-stream_loop", "-1", "-i", str(media_path), "-i", str(voice_mp3)]
        v_chain = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={FPS},trim=0:{safe_dur:.3f},setpts=PTS-STARTPTS,"
            f"ass='{ass_escaped}',format=yuv420p[vout]"
        )
    else:
        zoom_expr = (
            "min(zoom+0.0009,1.10)" if scene_index % 2 == 0 else "if(eq(on,1),1.10,max(1.0,zoom-0.0009))"
        )
        inputs = ["-loop", "1", "-i", str(media_path), "-i", str(voice_mp3)]
        v_chain = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},"
            f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={FPS},"
            f"trim=0:{safe_dur:.3f},setpts=PTS-STARTPTS,ass='{ass_escaped}',format=yuv420p[vout]"
        )

    # Voiceover audio is always normalized and padded/locked to safe_dur so it never cuts early
    audio_parts = [
        f"[1:a]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
        f"asetpts=PTS-STARTPTS,apad=whole_dur={safe_dur:.3f},atrim=0:{safe_dur:.3f}[vo]"
    ]
    mix_inputs = ["[vo]"]

    # Keep the source video's real original audio softly underneath narration when present
    if is_video and _has_audio_stream(media_path):
        audio_parts.append(
            f"[0:a]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"atrim=0:{safe_dur:.3f},asetpts=PTS-STARTPTS,"
            f"volume=0.16,afade=t=in:st=0:d=0.15,afade=t=out:st={max(0.15, safe_dur - 0.25):.3f}:d=0.25,"
            f"apad=whole_dur={safe_dur:.3f},atrim=0:{safe_dur:.3f}[clipbed]"
        )
        mix_inputs.append("[clipbed]")

    # Very subtle dark low ambient pulse bed (never overpowers voiceover)
    ambient_src = "sine=frequency=65:duration={:.3f},volume=0.02".format(safe_dur)
    inputs.extend(["-f", "lavfi", "-i", ambient_src])
    amb_idx = 2
    audio_parts.append(
        f"[{amb_idx}:a]aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
        f"asetpts=PTS-STARTPTS,atrim=0:{safe_dur:.3f}[amb]"
    )
    mix_inputs.append("[amb]")

    if sfx_path and sfx_path.is_file():
        inputs.extend(["-i", str(sfx_path)])
        sfx_idx = 3
        audio_parts.append(
            f"[{sfx_idx}:a]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"asetpts=PTS-STARTPTS,atrim=0:{min(3.0, safe_dur):.3f},volume=0.18,adelay=80|80,"
            f"apad=whole_dur={safe_dur:.3f},atrim=0:{safe_dur:.3f}[sfx]"
        )
        mix_inputs.append("[sfx]")

    audio_parts.append(
        f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=longest:dropout_transition=0:normalize=0,"
        f"atrim=0:{safe_dur:.3f},asetpts=PTS-STARTPTS[aout]"
    )

    filter_complex = ";".join([v_chain, *audio_parts])
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        *inputs,
        "-filter_complex", filter_complex,
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-r", str(FPS),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-t", f"{safe_dur:.3f}",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, timeout=180)


def _render_silent_visual_scene(
    media: dict[str, Any],
    cues: list[tuple[float, float, str]],
    on_screen_text: str,
    duration_sec: float,
    out_mp4: Path,
    width: int,
    height: int,
    is_short: bool,
    scene_index: int,
    work_dir: Path,
) -> bool:
    """Render one HD visual scene with synced ASS captions and optional soft source-clip ambience.

    Voiceover is intentionally NOT muxed per scene — the full-chapter Kokoro track is stitched
    with tight pauses and mastered through the studio vocal chain before final muxing.
    Returns True if the scene carries soft real source-clip audio.
    """
    safe_dur = max(0.8, round(duration_sec, 3))
    ass_path = work_dir / f"scene_{scene_index:03d}.ass"
    _write_ass_subtitles(ass_path, clamp_cues_to_audio_duration(cues, safe_dur), on_screen_text, width, height, is_short)
    ass_escaped = _escape_ffmpeg_filter_path(ass_path)

    media_path = Path(media["path"])
    is_video = media.get("media_type") == "video"
    keep_clip_audio = is_video and _has_audio_stream(media_path)
    frames = max(24, int(round(safe_dur * FPS)))

    if is_video:
        inputs = ["-stream_loop", "-1", "-i", str(media_path)]
        v_chain = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={FPS},trim=0:{safe_dur:.3f},setpts=PTS-STARTPTS,"
            f"ass='{ass_escaped}',format=yuv420p[vout]"
        )
    else:
        zoom_expr = (
            "min(zoom+0.0009,1.10)" if scene_index % 2 == 0 else "if(eq(on,1),1.10,max(1.0,zoom-0.0009))"
        )
        inputs = ["-loop", "1", "-i", str(media_path)]
        v_chain = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},"
            f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={FPS},"
            f"trim=0:{safe_dur:.3f},setpts=PTS-STARTPTS,ass='{ass_escaped}',format=yuv420p[vout]"
        )

    if keep_clip_audio:
        a_chain = (
            f"[0:a]aresample=48000:async=1:first_pts=0,"
            f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"atrim=0:{safe_dur:.3f},asetpts=PTS-STARTPTS,"
            f"volume=0.14,afade=t=in:st=0:d=0.15,afade=t=out:st={max(0.15, safe_dur - 0.25):.3f}:d=0.25,"
            f"apad=whole_dur={safe_dur:.3f},atrim=0:{safe_dur:.3f}[aout]"
        )
        cmd = [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", f"{v_chain};{a_chain}",
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-t", f"{safe_dur:.3f}",
            str(out_mp4),
        ]
    else:
        cmd = [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={safe_dur:.3f}",
            "-filter_complex", f"{v_chain};[1:a]atrim=0:{safe_dur:.3f},asetpts=PTS-STARTPTS[aout]",
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-t", f"{safe_dur:.3f}",
            str(out_mp4),
        ]
    subprocess.run(cmd, check=True, timeout=180)
    return keep_clip_audio


def _mux_longform_studio_master(
    segments: list[Path],
    mastered_voice_wav: Path,
    bgm_path: Path | None,
    sfx_events: list[tuple[float, Path]],
    total_dur: float,
    out_mp4: Path,
    bgm_db: int = LONGFORM_BGM_DB,
) -> None:
    """Mux visual track + studio-mastered continuous Kokoro voiceover + -24 dB ducked BGM + Wikimedia SFX."""
    _mux_segments_with_premixed_audio(
        segments=segments,
        bgm_path=bgm_path,
        sfx_events=sfx_events,
        total_dur=total_dur,
        out_mp4=out_mp4,
        sfx_cutoff_sec=None,
        sfx_vol=0.20,
        clip_gain=1.0,
        mastered_voice_wav=mastered_voice_wav,
        bgm_db=bgm_db,
        fade_in_sec=0.60,
        fade_out_sec=1.50,
        fallback_crf=22,
        mux_timeout_sec=300,
    )


def _concat_segments(segments: list[Path], out_mp4: Path) -> None:
    """Concatenate scenes uniformly with loudness normalization and faststart."""
    if not segments:
        raise ValueError("No segments to concatenate.")
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
        list_file = Path(fh.name)
        for seg in segments:
            esc = str(seg.resolve()).replace("'", "'\\''")
            fh.write(f"file '{esc}'\n")
    try:
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(list_file),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p", "-r", str(FPS),
                "-af", "aresample=48000:async=1:first_pts=0,loudnorm=I=-16:TP=-1.5:LRA=11",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-movflags", "+faststart",
                str(out_mp4),
            ],
            check=True,
            timeout=300,
        )
    finally:
        list_file.unlink(missing_ok=True)


def _create_thumbnail(out_png: Path, title_words: str, source_video: Path) -> None:
    """Extract a crisp frame and burn bold 2-3 word high-contrast thumbnail text."""
    try:
        raw_frame = out_png.with_suffix(".raw.png")
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", "1.0", "-i", str(source_video),
                "-frames:v", "1", "-vf", "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720",
                str(raw_frame),
            ],
            check=True,
            timeout=30,
        )
        from PIL import Image, ImageDraw, ImageFont

        img = Image.open(raw_frame).convert("RGBA")
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 90))
        img = Image.alpha_composite(img, overlay)
        draw = ImageDraw.Draw(img)
        font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        font = ImageFont.truetype(font_path, 118) if Path(font_path).is_file() else ImageFont.load_default()
        label = (title_words or "WATCH NOW").upper()[:24]
        bbox = draw.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        x = (1280 - tw) // 2
        y = (720 - th) // 2
        draw.text((x + 6, y + 6), label, font=font, fill=(0, 0, 0, 230))
        draw.text((x, y), label, font=font, fill=(255, 230, 0, 255), stroke_width=5, stroke_fill=(0, 0, 0, 255))
        img.convert("RGB").save(out_png, "PNG")
        raw_frame.unlink(missing_ok=True)
    except Exception as exc:
        log(f"  [thumbnail] skipped custom text overlay: {exc}")


def _build_description(script: dict[str, Any], chapter_times: list[tuple[float, str]]) -> str:
    parts = [script.get("hook", ""), ""]
    if script.get("format") == "long" and chapter_times:
        parts.append("Chapters:")
        for t, title in chapter_times:
            parts.append(f"{_format_timestamp(t)} {title}")
        parts.append("")
    if script.get("ending_takeaway"):
        parts.append(script["ending_takeaway"])
    if script.get("comment_question"):
        parts.append(script["comment_question"])
    parts.append("")
    parts.append(" ".join(script.get("hashtags") or []))
    return "\n".join(parts).strip()


WAT_TZ = timezone(timedelta(hours=1), name="WAT")  # Africa/Lagos (UTC+1, no DST)


def _compute_publish_at_utc(
    publish_at_hour_wat: int | None = None,
    publish_delay_minutes: int = 60,
    now_utc: datetime | None = None,
) -> str:
    """Compute an RFC 3339 UTC timestamp for YouTube `status.publishAt`.

    - If `publish_at_hour_wat` (0-23) is set, targets that hour today in Africa/Lagos (UTC+1).
      If GitHub Actions starts late and that slot is < 5 minutes away (or already past),
      automatically pushes `publishAt` forward to `now + max(10, publish_delay_minutes or 60)`
      minutes so YouTube never rejects it as being in the past.
    - Otherwise, if `publish_delay_minutes > 0`, schedules `now + publish_delay_minutes`.
    - Otherwise returns "" (upload as unscheduled private video).
    """
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    min_lead = timedelta(minutes=5)

    if publish_at_hour_wat is not None:
        if not (0 <= publish_at_hour_wat <= 23):
            raise ValueError(f"publish_at_hour_wat must be 0..23, got {publish_at_hour_wat}")
        now_wat = now.astimezone(WAT_TZ)
        target_wat = now_wat.replace(hour=publish_at_hour_wat, minute=0, second=0, microsecond=0)
        target_utc = target_wat.astimezone(timezone.utc)
        if target_utc < now + min_lead:
            fallback_min = max(10, publish_delay_minutes if publish_delay_minutes > 0 else 60)
            target_utc = now + timedelta(minutes=fallback_min)
    elif publish_delay_minutes > 0:
        target_utc = now + timedelta(minutes=publish_delay_minutes)
    else:
        return ""

    if target_utc.second > 0 or target_utc.microsecond > 0:
        target_utc = (target_utc + timedelta(minutes=1)).replace(second=0, microsecond=0)
    return target_utc.strftime("%Y-%m-%dT%H:%M:00Z")


def _format_publish_label(publish_at_utc: str) -> str:
    if not publish_at_utc:
        return "private (unscheduled)"
    dt_utc = datetime.strptime(publish_at_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    dt_wat = dt_utc.astimezone(WAT_TZ)
    return f"{dt_wat.strftime('%Y-%m-%d %H:%M')} WAT ({publish_at_utc})"


def _format_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(float(seconds) * 1000)))
    h, rem = divmod(ms_total, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _write_srt_file(out_srt: Path, cues: list[tuple[float, float, str]]) -> Path | None:
    """Write a clean SubRip (.srt) transcript file matching on-screen cards or narration cues."""
    clean_cues = [
        (max(0.0, float(st)), max(float(st) + 0.25, float(en)), re.sub(r"\s+", " ", str(txt or "")).strip())
        for st, en, txt in cues
        if str(txt or "").strip()
    ]
    if not clean_cues:
        return None
    blocks: list[str] = []
    for idx, (st, en, txt) in enumerate(clean_cues, start=1):
        blocks.append(f"{idx}\n{_format_srt_time(st)} --> {_format_srt_time(en)}\n{txt}\n")
    out_srt.parent.mkdir(parents=True, exist_ok=True)
    out_srt.write_text("\n".join(blocks), encoding="utf-8")
    return out_srt


def _parse_extra_tags(raw: str | list[str] | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        pieces = [str(x) for x in raw]
    else:
        pieces = re.split(r"[,\n;]+", str(raw))
    out: list[str] = []
    for p in pieces:
        cleaned = re.sub(r"\s+", " ", p.strip().lstrip("#")).strip()[:40]
        if cleaned:
            out.append(cleaned)
    return out


def _build_youtube_tags(
    topic: str,
    title: str,
    item_names: list[str] | None = None,
    hashtags: list[str] | None = None,
    extra_tags: list[str] | None = None,
    is_short: bool = True,
    max_total_chars: int = 490,
    max_tags: int = 30,
) -> list[str]:
    """Build 20-30 rich, deduplicated YouTube SEO tags strictly within YouTube's 500-char limit."""
    lower = f"{topic} {title}".lower()
    raw_candidates: list[str] = []

    # 1. User-supplied custom extra tags ALWAYS get top priority
    raw_candidates.extend(_parse_extra_tags(extra_tags))

    # 2. Exact topic & cleaned title phrases
    clean_topic = re.sub(r"\s+", " ", re.sub(r"#\w+", "", str(topic or ""))).strip()
    clean_title = re.sub(r"\s+", " ", re.sub(r"#\w+", "", str(title or ""))).strip()
    if clean_topic:
        raw_candidates.append(clean_topic)
    if clean_title and clean_title.lower() != clean_topic.lower():
        raw_candidates.append(clean_title)

    # 3. Featured item names (great search intent!)
    for name in (item_names or []):
        nm = re.sub(r"\s+", " ", str(name or "")).strip()
        if nm:
            raw_candidates.append(nm)

    # 4. Script hashtags (stripped of '#')
    for h in (hashtags or []):
        hc = str(h or "").lstrip("#").strip()
        if hc:
            raw_candidates.append(hc)

    # 5. Category-specific high-intent search tags
    if any(k in lower for k in ("currency", "currencies", "banknote", "money", "coin", "dollar", "franc", "yen", "euro", "peso", "rupee", "pound")):
        raw_candidates += [
            "most beautiful currencies", "beautiful banknotes", "world currency", "currency design",
            "most beautiful money", "rare banknotes", "colorful money", "paper money", "banknote art",
            "global currencies", "money around the world",
        ]
    elif any(k in lower for k in ("animal", "animals", "wildlife", "cat", "cats", "leopard", "tiger", "horse", "horses", "fish", "butterfly", "butterflies")):
        raw_candidates += [
            "most beautiful animals", "beautiful wildlife", "rare animals", "stunning animals",
            "nature beauty", "wildlife photography", "amazing creatures", "animals of the world",
        ]
    elif any(k in lower for k in ("bird", "birds", "plumage", "parrot", "peacock", "eagle")):
        raw_candidates += [
            "most beautiful birds", "colorful birds", "exotic birds", "bird watching",
            "rare birds", "nature photography", "stunning wildlife",
        ]
    elif any(k in lower for k in ("tribe", "tribes", "culture", "cultures", "traditional", "attire", "outfit", "outfits", "dress")):
        raw_candidates += [
            "most beautiful tribes", "world cultures", "traditional attire", "cultural heritage",
            "indigenous cultures", "traditional fashion", "beautiful traditions",
        ]
    elif any(k in lower for k in ("flower", "flowers", "garden", "gardens", "plant", "plants", "bloom")):
        raw_candidates += [
            "most beautiful flowers", "rare flowers", "stunning gardens", "botanical beauty",
            "nature blooms", "colorful flowers", "flower photography",
        ]
    elif any(k in lower for k in ("place", "places", "island", "beach", "waterfall", "lake", "village", "mountain", "forest", "castle", "palace", "cathedral", "mosque", "library")):
        raw_candidates += [
            "most beautiful places", "travel inspiration", "bucket list places", "stunning destinations",
            "world wonders", "scenic beauty", "dream travel", "hidden gems",
        ]
    elif any(k in lower for k in ("gem", "gems", "gemstone", "crystal", "diamond", "ruby", "emerald")):
        raw_candidates += [
            "most beautiful gemstones", "rare crystals", "natural minerals", "precious stones",
            "gemstone beauty", "sparkling gems",
        ]
    elif any(k in lower for k in ("car", "cars", "supercar", "hypercar", "luxury")):
        raw_candidates += [
            "most beautiful cars", "luxury supercars", "exotic cars", "dream cars", "car design",
        ]

    # 6. Core niche + format tags
    raw_candidates += [
        "most beautiful", "most beautiful in the world", "beautiful things", "top 5",
        "visual countdown", "stunning visuals", "amazing world", "beauty of the world",
    ]
    if is_short:
        raw_candidates += ["shorts", "youtube shorts", "viral shorts", "trending shorts", "short video"]
    else:
        raw_candidates += ["documentary", "full documentary", "educational", "world facts", "deep dive"]

    # Deduplicate cleanly and stay strictly within YouTube's 500-char combined limit (counting commas)
    final_tags: list[str] = []
    seen: set[str] = set()
    total_chars = 0
    for cand in raw_candidates:
        tag = re.sub(r"[<>\"#,]+", " ", str(cand or "")).strip()
        tag = re.sub(r"\s+", " ", tag)[:60].strip()
        if not tag or len(tag) < 2:
            continue
        key = tag.lower()
        if key in seen:
            continue
        added_len = len(tag) + (1 if final_tags else 0)
        if total_chars + added_len > max_total_chars:
            continue
        seen.add(key)
        final_tags.append(tag)
        total_chars += added_len
        if len(final_tags) >= max_tags:
            break
    return final_tags


def _choose_youtube_category_id(topic: str, title: str = "", override: str = "auto") -> str:
    ov = str(override or "auto").strip()
    if ov and ov.lower() != "auto" and ov.isdigit():
        return ov
    lower = f"{topic} {title}".lower()
    if any(k in lower for k in ("animal", "animals", "bird", "birds", "wildlife", "fish", "butterfly", "butterflies", "horse", "horses", "cat", "cats", "dog", "dogs", "leopard", "tiger")):
        return "15"  # Pets & Animals
    if any(k in lower for k in ("car", "cars", "supercar", "hypercar", "vehicle", "train", "plane", "jet", "ship")):
        return "2"   # Autos & Vehicles
    if any(k in lower for k in ("place", "places", "island", "beach", "waterfall", "lake", "mountain", "forest", "village", "country", "city", "travel", "castle", "palace", "wonder")):
        return "19"  # Travel & Events
    if any(k in lower for k in ("tribe", "tribes", "culture", "cultures", "people", "outfit", "attire", "dress", "fashion", "wedding", "tradition")):
        return "22"  # People & Blogs
    if any(k in lower for k in ("space", "nasa", "planet", "galaxy", "science", "tech", "engine", "gemstone", "crystal", "mineral")):
        return "28"  # Science & Technology
    if any(k in lower for k in ("funny", "comedy", "entertainment", "celebrity", "movie")):
        return "24"  # Entertainment
    return "27"      # Education (ideal for currencies, history, libraries, facts)


def _resolve_playlist_name(topic: str, custom_playlist: str = "") -> str:
    clean_custom = re.sub(r"\s+", " ", str(custom_playlist or "")).strip()
    if clean_custom:
        return clean_custom[:120]
    lower = (topic or "").lower()
    if any(k in lower for k in ("currency", "currencies", "banknote", "money", "coin")):
        return "Most Beautiful Currencies"
    if any(k in lower for k in ("animal", "animals", "wildlife", "horse", "cat", "fish", "butterfly")):
        return "Most Beautiful Animals"
    if any(k in lower for k in ("bird", "birds")):
        return "Most Beautiful Birds"
    if any(k in lower for k in ("tribe", "tribes", "culture", "cultures", "attire", "outfit")):
        return "Most Beautiful Tribes & Cultures"
    if any(k in lower for k in ("flower", "flowers", "garden", "gardens")):
        return "Most Beautiful Flowers & Gardens"
    if any(k in lower for k in ("castle", "palace", "library", "cathedral", "mosque", "architecture")):
        return "Most Beautiful Architecture"
    if any(k in lower for k in ("gem", "gemstone", "crystal")):
        return "Most Beautiful Gemstones"
    if any(k in lower for k in ("place", "places", "island", "beach", "waterfall", "lake", "village", "forest", "mountain")):
        return "Most Beautiful Places"
    return "Most Beautiful Things in the World"


def _maybe_upload_captions(youtube: Any, video_id: str, srt_path: Path | None, language: str) -> str:
    if not srt_path or not srt_path.is_file():
        return "skipped_no_srt"
    try:
        from googleapiclient.http import MediaFileUpload

        youtube.captions().insert(
            part="snippet",
            body={
                "snippet": {
                    "videoId": video_id,
                    "language": language,
                    "name": f"Subtitles ({language})",
                    "isDraft": False,
                }
            },
            media_body=MediaFileUpload(str(srt_path), mimetype="application/x-subrip", resumable=False),
        ).execute()
        log(f"  [captions] uploaded {srt_path.name} ({language}) to video {video_id}")
        return f"uploaded:{srt_path.name}"
    except Exception as exc:
        log(f"  [captions] skipped ({str(exc)[:100]}) — file saved at output/{srt_path.name}")
        return f"saved_local:{srt_path.name}"


def _maybe_post_comment(youtube: Any, video_id: str, comment_text: str) -> str:
    clean = re.sub(r"\s+", " ", str(comment_text or "")).strip()
    if not clean:
        return "skipped_empty"
    try:
        youtube.commentThreads().insert(
            part="snippet",
            body={
                "snippet": {
                    "videoId": video_id,
                    "topLevelComment": {"snippet": {"textOriginal": clean[:900]}},
                }
            },
        ).execute()
        log(f"  [comment] posted engagement prompt on video {video_id} (pin it in YouTube Studio)")
        return "posted_needs_studio_pin"
    except Exception as exc:
        log(f"  [comment] skipped API post ({str(exc)[:100]}) — saved at output/pinned_comment.txt")
        return "saved_local:pinned_comment.txt"


def _maybe_add_to_playlist(youtube: Any, video_id: str, playlist_name: str) -> str:
    clean = re.sub(r"\s+", " ", str(playlist_name or "")).strip()
    if not clean:
        return "skipped_empty"
    try:
        pl_id = ""
        pl_list = youtube.playlists().list(part="snippet", mine=True, maxResults=50).execute()
        for item in pl_list.get("items") or []:
            title = str((item.get("snippet") or {}).get("title") or "").strip()
            if title.lower() == clean.lower():
                pl_id = str(item.get("id") or "")
                break
        if not pl_id:
            created = youtube.playlists().insert(
                part="snippet,status",
                body={
                    "snippet": {"title": clean[:140], "description": f"Curated videos featuring {clean}."},
                    "status": {"privacyStatus": "public"},
                },
            ).execute()
            pl_id = str(created.get("id") or "")
        if pl_id:
            youtube.playlistItems().insert(
                part="snippet",
                body={
                    "snippet": {
                        "playlistId": pl_id,
                        "resourceId": {"kind": "youtube#video", "videoId": video_id},
                    }
                },
            ).execute()
            log(f"  [playlist] added video {video_id} to playlist '{clean}' ({pl_id})")
            return f"added:{clean}"
        return "failed_no_playlist_id"
    except Exception as exc:
        log(f"  [playlist] skipped API grouping ({str(exc)[:100]}) — recommended playlist: '{clean}'")
        return f"manual:{clean}"


def _maybe_write_analytics_and_top_topics(youtube: Any, out_dir: Path, history: dict[str, Any]) -> None:
    """When OAuth permits read access, inspect recent uploads to flag top performers for future remakes."""
    try:
        ch_resp = youtube.channels().list(part="contentDetails", mine=True).execute()
        items = ch_resp.get("items") or []
        uploads_pl = (((items[0].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads") if items else "")
        if not uploads_pl:
            return
        pl_resp = youtube.playlistItems().list(part="snippet", playlistId=uploads_pl, maxResults=15).execute()
        vid_ids = [
            str(((it.get("snippet") or {}).get("resourceId") or {}).get("videoId") or "")
            for it in (pl_resp.get("items") or [])
        ]
        vid_ids = [v for v in vid_ids if v]
        if not vid_ids:
            return
        st_resp = youtube.videos().list(part="snippet,statistics", id=",".join(vid_ids)).execute()
        rows: list[dict[str, Any]] = []
        for v in (st_resp.get("items") or []):
            snip = v.get("snippet") or {}
            stats = v.get("statistics") or {}
            views = int(stats.get("viewCount") or 0)
            likes = int(stats.get("likeCount") or 0)
            comments = int(stats.get("commentCount") or 0)
            score = views + likes * 12 + comments * 20
            rows.append({
                "id": v.get("id"),
                "title": snip.get("title", ""),
                "views": views,
                "likes": likes,
                "comments": comments,
                "engagement_score": score,
            })
        rows.sort(key=lambda r: -r["engagement_score"])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "analytics_report.json").write_text(
            json.dumps({"checked_at": datetime.now(timezone.utc).isoformat(), "videos": rows}, indent=2),
            encoding="utf-8",
        )
        top_titles = [r["title"] for r in rows[:5] if r["title"] and r["views"] > 0]
        if top_titles:
            existing = list(history.get("top_topics") or [])
            for t in top_titles:
                if t not in existing:
                    existing.append(t)
            history["top_topics"] = existing[-30:]
            log(f"  [analytics] saved output/analytics_report.json ({len(rows)} videos; top='{top_titles[0][:50]}')")
    except Exception:
        # Token likely has upload-only scope; keep Studio CTR/retention reminder in youtube_checklist.txt.
        pass


def _write_growth_pack(
    out_dir: Path,
    *,
    title: str,
    tags: list[str],
    category_id: str,
    language: str,
    playlist_name: str,
    pinned_comment: str,
    srt_path: Path | None,
    thumb_message: str,
    publish_label: str,
    is_short: bool,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    tags_csv = ", ".join(tags)
    (out_dir / "tags.txt").write_text(tags_csv + "\n", encoding="utf-8")
    (out_dir / "pinned_comment.txt").write_text((pinned_comment or "").strip() + "\n", encoding="utf-8")
    lines = [
        "YOUTUBE GROWTH & UPLOAD CHECKLIST",
        f"Format: {'Short (9:16, no voiceover, seamless loop CTA)' if is_short else 'Long-form (16:9, chapters + narration)'}",
        f"Title: {title}",
        f"Scheduled Publish: {publish_label}",
        f"Category ID: {category_id}",
        f"Language: {language}",
        f"Playlist: {playlist_name}",
        f"Tags ({len(tags)}, {len(tags_csv)} chars): {tags_csv}",
        f"Subtitles (.srt): {srt_path.name if srt_path and srt_path.is_file() else 'none'}",
        f"Thumbnail: {thumb_message}",
        f"Pinned Comment Prompt: {pinned_comment}",
        "",
        "Quick YouTube Studio checks after publish:",
        "- Pin the posted comment (or paste output/pinned_comment.txt and pin it).",
        "- Add End Screens & Info Cards (long-form) — YouTube Studio only.",
        "- Review CTR & Audience Retention graphs after 24-48h; rerun with remake_top_topic=true to iterate winners.",
    ]
    (out_dir / "youtube_checklist.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def upload_to_youtube(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    token_json_str: str,
    notify_subscribers: bool = False,
    publish_at_utc: str = "",
    thumbnail_path: Path | None = None,
    category_id: str = "27",
    language: str = "en",
    srt_path: Path | None = None,
    pinned_comment: str = "",
    playlist_name: str = "",
    out_dir: Path | None = None,
    history: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from google.auth.transport.requests import Request as GoogleRequest
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    info = json.loads(token_json_str)
    if not isinstance(info, dict):
        raise RuntimeError("YOUTUBE_TOKEN_JSON must be a valid JSON object.")
    # Preserve whatever scopes are already in YOUTUBE_TOKEN_JSON (fallback to youtube.upload).
    raw_scopes = info.get("scopes") or info.get("scope")
    if isinstance(raw_scopes, str):
        scopes = [s.strip() for s in raw_scopes.split() if s.strip()]
    elif isinstance(raw_scopes, list):
        scopes = [str(s).strip() for s in raw_scopes if str(s).strip()]
    else:
        scopes = []
    if not scopes:
        scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    creds = Credentials.from_authorized_user_info(info, scopes=scopes)
    if not creds.valid and creds.refresh_token:
        creds.refresh(GoogleRequest())

    youtube = build("youtube", "v3", credentials=creds)
    clean_lang = re.sub(r"[^a-zA-Z\-]", "", str(language or "en")).strip() or "en"
    clean_cat = str(category_id or "27").strip()
    if not clean_cat.isdigit():
        clean_cat = "27"

    # Build final sanitized tag list strictly under YouTube's 500-char limit (up to 30 tags).
    clean_tags: list[str] = []
    seen_t: set[str] = set()
    used_chars = 0
    for t in tags:
        tc = re.sub(r"[<>\"#,]+", " ", str(t or "").lstrip("#")).strip()[:60]
        if not tc or len(tc) < 2 or tc.lower() in seen_t:
            continue
        add_len = len(tc) + (1 if clean_tags else 0)
        if used_chars + add_len > 490:
            break
        seen_t.add(tc.lower())
        clean_tags.append(tc)
        used_chars += add_len
        if len(clean_tags) >= 30:
            break

    status_body: dict[str, Any] = {
        "privacyStatus": "private",
        "selfDeclaredMadeForKids": False,
    }
    if publish_at_utc:
        status_body["publishAt"] = publish_at_utc

    body = {
        "snippet": {
            "title": title[:95],
            "description": description[:4900],
            "tags": clean_tags,
            "categoryId": clean_cat,
            "defaultLanguage": clean_lang,
            "defaultAudioLanguage": clean_lang,
        },
        "status": status_body,
    }
    media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True, mimetype="video/mp4")
    req = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
        notifySubscribers=notify_subscribers,
    )
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    video_id = resp.get("id")
    result: dict[str, Any] = {
        "id": video_id,
        "url": f"https://youtu.be/{video_id}",
        "privacyStatus": "private",
        "categoryId": clean_cat,
        "language": clean_lang,
        "tagsCount": len(clean_tags),
    }
    if publish_at_utc:
        result["publishAt"] = publish_at_utc

    if video_id and thumbnail_path and thumbnail_path.is_file():
        size_bytes = thumbnail_path.stat().st_size
        if size_bytes > 2 * 1024 * 1024:
            result["thumbnail"] = f"skipped_over_2mb ({size_bytes / (1024 * 1024):.2f} MB)"
            log(f"::warning::Skipped YouTube thumbnail upload because '{thumbnail_path.name}' exceeds 2 MB (image kept untouched).")
        else:
            mime_map = {
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".png": "image/png",
                ".webp": "image/webp",
            }
            thumb_mime = mime_map.get(thumbnail_path.suffix.lower(), "image/jpeg")
            # Wait for YouTube video processing to succeed before calling thumbnails.set
            # (calling thumbnails.set too early on Shorts can return 200 OK yet get ignored/overwritten!).
            can_poll_status = True
            proc_deadline = time.monotonic() + 75.0
            polled_succeeded = False
            while can_poll_status and time.monotonic() < proc_deadline:
                try:
                    info_resp = youtube.videos().list(part="processingDetails", id=video_id).execute()
                    items_list = info_resp.get("items") or []
                    proc_status = str(
                        ((items_list[0].get("processingDetails") or {}).get("processingStatus") if items_list else "")
                    ).lower()
                    if proc_status in ("succeeded", "terminated", "failed"):
                        log(f"  [thumbnail] YouTube processingStatus='{proc_status}' for video {video_id}")
                        polled_succeeded = proc_status == "succeeded"
                        break
                    log(f"  [thumbnail] waiting for YouTube processing ({proc_status or 'pending'}) on {video_id}...")
                    time.sleep(8)
                except Exception as poll_exc:
                    poll_http = getattr(getattr(poll_exc, "resp", None), "status", None)
                    log(
                        f"  [thumbnail] processing status check unavailable ({poll_http or type(poll_exc).__name__}); "
                        "waiting 20s before uploading thumbnail..."
                    )
                    can_poll_status = False
            if not polled_succeeded and not can_poll_status:
                time.sleep(20)

            last_exc: Exception | None = None
            for attempt, delay_sec in enumerate((0, 15, 25), start=1):
                if delay_sec:
                    log(
                        f"  [thumbnail] waiting {delay_sec}s before retry {attempt}/3 "
                        f"for YouTube video {video_id}..."
                    )
                    time.sleep(delay_sec)
                try:
                    thumb_resp = youtube.thumbnails().set(
                        videoId=video_id,
                        media_body=MediaFileUpload(str(thumbnail_path), mimetype=thumb_mime, resumable=False),
                    ).execute()
                    resp_items = (thumb_resp or {}).get("items") or []
                    result["thumbnail"] = f"uploaded_raw:{thumbnail_path.name}"
                    log(
                        f"  [thumbnail] attached raw unedited thumbnail '{thumbnail_path.name}' "
                        f"to YouTube video {video_id} (accepted_keys={list(resp_items[0].keys()) if resp_items else []})"
                    )
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
                    http_status = getattr(getattr(exc, "resp", None), "status", None)
                    log(f"  [thumbnail] attempt {attempt}/3 failed for '{thumbnail_path.name}': {exc}")
                    if http_status in (401, 403):
                        break
            if last_exc is not None:
                result["thumbnail"] = f"failed:{str(last_exc)[:120]}"
                log(
                    f"::warning::Could not set custom YouTube thumbnail '{thumbnail_path.name}': {last_exc}"
                )

    if video_id:
        result["captions"] = _maybe_upload_captions(youtube, video_id, srt_path, clean_lang)
        result["comment"] = _maybe_post_comment(youtube, video_id, pinned_comment)
        result["playlist"] = _maybe_add_to_playlist(youtube, video_id, playlist_name)
        if out_dir is not None and history is not None:
            _maybe_write_analytics_and_top_topics(youtube, out_dir, history)

    return result


def run_visual_short_pipeline(
    topic: str,
    out_dir: Path,
    dry_run: bool,
    skip_upload: bool,
    notify_subscribers: bool,
    test_offline: bool,
    bgm_arg: str = "auto",
    history_path: Path = DEFAULT_HISTORY_PATH,
    publish_at_hour_wat: int | None = None,
    publish_delay_minutes: int = 60,
    voice: str | None = None,
    speed: float | None = None,
    extra_tags: str = "",
    language: str = "en",
    playlist_name: str = "",
    category_id: str = "auto",
    remake_top_topic: bool = False,
) -> dict[str, Any]:
    """Build a unique 30s Top-5 Short with studio-mastered Kokoro ONNX voiceover:
    - 0:00 - 0:02 Intro Hook (always first)
    - 0:02 - 0:27 Five countdown items (#5 -> #1, 5.0s each)
    - 0:27 - 0:30 Outro ('FOLLOW FOR MORE', zero extra SFX/cards after outro)
    - Warm human Kokoro ONNX narration per card + dead-air trim + STUDIO_VOCAL_CHAIN + -24 dB ducked BGM
    - Safe-zone drawtext boxes (y=450..1200, box=1:boxcolor=black@0.5:boxborderw=15)
    - Mandatory exact-match video -> exact-match zoomed image -> else restart AFRESH with new topic (no blank/blurred background!).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    width, height = 1080, 1920
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    history = _load_history(history_path)
    pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
    pexels_key = os.getenv("PEXELS_API_KEY", "").strip()
    unsplash_key = os.getenv("UNSPLASH_ACCESS_KEY", "").strip()
    coverr_key = os.getenv("COVERR_API_KEY", "").strip()
    freesound_key = os.getenv("FREESOUND_API_KEY", "").strip()
    log(
        f"Short visual mode (no voiceover): topic({LISTICLE_INTRO_SEC:.1f}s) -> "
        f"[black name card({LISTICLE_NAME_CARD_SEC:.1f}s) -> clean media({LISTICLE_ITEM_SEC:.1f}s, info hides at {LISTICLE_INFO_HIDE_SEC:.1f}s)] "
        f"-> outro({LISTICLE_OUTRO_SEC:.1f}s)"
    )

    import time

    fetch_deadline = time.monotonic() + MAX_SHORT_WALL_SEC
    excluded_topics = list(history.get("used_topics", []))
    tried_topics: list[str] = []
    max_attempts = 1 if (dry_run or test_offline) else MAX_TOPIC_ATTEMPTS

    chosen_listicle: dict[str, Any] | None = None
    chosen_bgm_path: Path | None = None
    chosen_bgm_id = ""
    chosen_used_urls: set[str] = set()

    with tempfile.TemporaryDirectory(prefix="yt_short_") as tmp:
        work_dir = Path(tmp)
        text_dir = work_dir / "drawtext"
        sfx_dir = work_dir / "sfx"
        item_media_list: list[dict[str, Any]] = []

        for attempt in range(1, max_attempts + 1):
            if not (dry_run or test_offline) and time.monotonic() >= fetch_deadline:
                log(f"  [BUDGET] Hit {MAX_SHORT_WALL_SEC:.0f}s wall-clock budget — stopping topic retries cleanly.")
                break
            attempt_topic = topic if (attempt == 1 and topic) else _pick_unique_topic(
                "short", {**history, "used_topics": excluded_topics}, api_key, test_offline, remake_top=remake_top_topic
            )
            tried_topics.append(attempt_topic)
            excluded_topics.append(attempt_topic)

            bgm_path, bgm_id = _select_short_bgm(attempt_topic, bgm_arg, last_bgm_id=history.get("last_bgm_id", ""))
            log(
                f"Starting VISUAL SHORT pipeline (attempt {attempt}/{max_attempts}) | "
                f"topic='{attempt_topic}' | timeline=0-2s intro / 2-27s items / 27-30s outro"
            )
            log(f"  Selected background music: {bgm_path.name if bgm_path else 'FFmpeg ambient fallback'}")

            if test_offline:
                listicle = _build_offline_listicle(attempt_topic)
            else:
                listicle = generate_visual_listicle_with_gemini(
                    attempt_topic, api_key, avoid_items=history.get("used_items", [])
                )

            items = listicle["items"]
            strict_json = _to_strict_showrunner_json(listicle)
            (out_dir / "script.json").write_text(json.dumps(strict_json, indent=2, ensure_ascii=False), encoding="utf-8")
            (out_dir / "blueprint.json").write_text(json.dumps(listicle, indent=2, ensure_ascii=False), encoding="utf-8")
            log(f"Listicle ready: '{listicle['video_title']}' ({len(items)} verified items, {listicle.get('total_spoken_words', 0)} words -> FOLLOW FOR MORE)")

            if dry_run:
                log("Dry-run complete — blueprint saved to output/blueprint.json.")
                return {
                    "status": "dry-run",
                    "title": listicle["video_title"],
                    "items": len(items),
                    "bgm": bgm_path.name if bgm_path else "",
                }

            media_dir = work_dir / f"media_attempt_{attempt}"
            media_dir.mkdir(parents=True, exist_ok=True)
            attempt_used_urls: set[str] = set(history.get("used_urls", []))
            attempt_media: list[dict[str, Any]] = []
            missing_item: dict[str, Any] | None = None
            rejected_item_names: list[str] = list(history.get("used_items", []))
            replacements_used = 0
            max_replacements_per_topic = 3

            for idx, item in enumerate(items, start=1):
                media: dict[str, Any] | None = None
                current_item = item
                slot_tries = 0
                while True:
                    if not test_offline:
                        alt_names = (
                            [current_item["canonical_name"]]
                            if current_item.get("canonical_name") and current_item["canonical_name"] != current_item["name"]
                            else []
                        )
                        visual_verifier = _make_visual_verifier(
                            subject=current_item["name"],
                            topic_context=listicle["chosen_topic"],
                            caption_hint=current_item.get("caption_text") or "",
                            api_key=api_key,
                        )
                        media = fetch_best_visual_media(
                            current_item["search_queries"],
                            media_dir,
                            used_urls=attempt_used_urls,
                            pixabay_api_key=pixabay_key,
                            pexels_api_key=pexels_key,
                            unsplash_api_key=unsplash_key,
                            coverr_api_key=coverr_key,
                            required_subject=current_item["name"],
                            alternate_names=alt_names,
                            must_match_terms=current_item.get("must_match_terms"),
                            forbidden_terms=current_item.get("forbidden_terms"),
                            topic_context=listicle["chosen_topic"],
                            prefer_vertical=True,
                            verify_visual_fn=visual_verifier,
                        )
                    else:
                        media = _generate_fallback_backdrop(media_dir / f"offline_bg_{idx:02d}.png", width, height, idx)

                    if media:
                        if current_item is not item:
                            items[idx - 1] = current_item
                            item = current_item
                        break

                    rejected_item_names.append(current_item["name"])
                    if test_offline or slot_tries >= 2 or replacements_used >= max_replacements_per_topic:
                        break

                    slot_tries += 1
                    replacements_used += 1
                    keep_names = [it["name"] for pos, it in enumerate(items) if pos != (idx - 1)]
                    log(
                        f"  [SWAP ITEM] #{current_item['rank']} '{current_item['name']}' had no verified media — "
                        f"requesting a more iconic replacement ({replacements_used}/{max_replacements_per_topic})..."
                    )
                    replacement = _replace_missing_listicle_item_with_gemini(
                        listicle["chosen_topic"],
                        current_item,
                        keep_names=keep_names,
                        rejected_names=rejected_item_names,
                        api_key=api_key,
                    )
                    if not replacement:
                        break
                    current_item = replacement

                if not media:
                    missing_item = item
                    log(
                        f"  [ABORT TOPIC] Item #{item['rank']} '{item['name']}' has NO exact-match video or high-res image "
                        f"even after replacement. Refusing to render a dark/blurred background — restarting AFRESH with a new topic!"
                    )
                    break

                log(
                    f"  Item #{item['rank']} '{item['name']}': {media['source']}:{media['media_type']} "
                    f"| score={media.get('relevance_score', 0):.2f} | rejected={media.get('rejected_off_topic', 0)} "
                    f"| title='{str(media.get('title') or '')[:55]}'"
                )
                item["matched_media"] = {
                    "source": media.get("source", ""),
                    "media_type": media.get("media_type", ""),
                    "title": str(media.get("title") or "")[:90],
                    "score": media.get("relevance_score", 0),
                    "match_reason": media.get("match_reason", ""),
                    "rejected_off_topic": media.get("rejected_off_topic", 0),
                }
                attempt_media.append(media)

            if missing_item is None and len(attempt_media) == len(items):
                chosen_listicle = listicle
                chosen_bgm_path = bgm_path
                chosen_bgm_id = bgm_id
                chosen_used_urls = attempt_used_urls
                item_media_list = attempt_media
                break

        if not chosen_listicle or len(item_media_list) != len(chosen_listicle["items"]):
            raise RuntimeError(
                f"Terminated cleanly after {max_attempts} fresh topic attempts ({tried_topics}): "
                "could not verify an exact-match video or high-resolution image for every item. "
                "No dark, blurred, or empty background was rendered."
            )

        listicle = chosen_listicle
        items = listicle["items"]
        bgm_path = chosen_bgm_path
        bgm_id = chosen_bgm_id
        used_urls = chosen_used_urls

        # Update saved strict script.json and runtime blueprint.json with verified media matches
        (out_dir / "script.json").write_text(json.dumps(_to_strict_showrunner_json(listicle), indent=2, ensure_ascii=False), encoding="utf-8")
        (out_dir / "blueprint.json").write_text(json.dumps(listicle, indent=2, ensure_ascii=False), encoding="utf-8")

        intro_bg = item_media_list[-1]   # strongest #1 visual opens the topic card
        cta_obj = listicle["cta"]
        cta_line = cta_obj["comment_question"] or cta_obj["caption_text"]

        intro_dur = LISTICLE_INTRO_SEC
        name_card_dur = LISTICLE_NAME_CARD_SEC
        item_media_dur = LISTICLE_ITEM_SEC
        info_hide_sec = LISTICLE_INFO_HIDE_SEC
        outro_dur = LISTICLE_OUTRO_SEC

        segments: list[Path] = []
        sfx_events: list[tuple[float, Path]] = []
        audio_windows: list[tuple[float, float]] = []
        srt_cues: list[tuple[float, float, str]] = []
        cursor = 0.0

        preserve_full = _is_currency_context(listicle["chosen_topic"])

        # 1. Opening Topic Card (shows topic clearly; never persistent behind items #5-#1)
        intro_dt = _build_safe_zone_drawtext_filters(
            text_dir,
            card_type="intro",
            width=width,
            height=height,
            duration_sec=intro_dur,
            title=listicle["intro_title"],
            total_items=len(items),
            prefix="intro",
        )
        intro_mp4 = work_dir / "card_00_intro.mp4"
        intro_has_audio = _render_listicle_visual_card(
            intro_bg, intro_dt, "intro", intro_dur, intro_mp4, width, height, 0,
            preserve_full_frame=preserve_full,
        )
        if intro_has_audio:
            audio_windows.append((cursor, cursor + intro_dur))
        segments.append(intro_mp4)
        srt_cues.append((cursor, cursor + intro_dur, listicle["video_title"]))
        intro_sfx = fetch_best_sfx("whoosh", sfx_dir, freesound_api_key=freesound_key)
        if intro_sfx.get("path"):
            sfx_events.append((0.05, Path(intro_sfx["path"])))
        cursor += intro_dur

        # 2. For each place (#N -> #1):
        #    (a) Pure BLACK screen carrying ONLY rank & place name
        #    (b) Clean video/image carrying ONLY brief info text that disappears at exactly 3.5 seconds!
        for idx, (item, media) in enumerate(zip(items, item_media_list), start=1):
            # (a) Black-screen place-name reveal card
            name_dt = _build_safe_zone_drawtext_filters(
                text_dir,
                card_type="item_title",
                width=width,
                height=height,
                duration_sec=name_card_dur,
                title=item["label"],
                rank=item["rank"],
                total_items=len(items),
                prefix=f"title_{idx:02d}",
            )
            title_mp4 = work_dir / f"card_{idx:02d}_title.mp4"
            _render_black_title_card(name_dt, name_card_dur, title_mp4, width, height)
            segments.append(title_mp4)
            sfx_info = fetch_best_sfx(item.get("sfx_cue") or "whoosh", sfx_dir, freesound_api_key=freesound_key)
            if sfx_info.get("path"):
                sfx_events.append((cursor + 0.05, Path(sfx_info["path"])))
            cursor += name_card_dur

            # (b) Clean video/image card — NO rank, NO name banner, ONLY brief info disappearing at 3.5s
            info_dt = _build_safe_zone_drawtext_filters(
                text_dir,
                card_type="item_info",
                width=width,
                height=height,
                duration_sec=item_media_dur,
                fact=item["caption_text"],
                prefix=f"info_{idx:02d}",
                text_hide_at=info_hide_sec,
            )
            media_mp4 = work_dir / f"card_{idx:02d}_media.mp4"
            has_a = _render_listicle_visual_card(
                media, info_dt, "item_info", item_media_dur, media_mp4, width, height, idx,
                preserve_full_frame=preserve_full or _is_currency_context(item["name"]),
            )
            if has_a:
                audio_windows.append((cursor, cursor + item_media_dur))
                log(f"    -> keeping real video audio on #{item['rank']} '{item['label']}'")
            segments.append(media_mp4)
            srt_cues.append((cursor - name_card_dur, cursor, f"#{item['rank']} {item['label']}"))
            srt_cues.append((cursor, cursor + info_hide_sec, item["caption_text"]))
            log(
                f"  [card] #{item['rank']} '{item['label']}': black-name={name_card_dur:.1f}s -> "
                f"media={item_media_dur:.1f}s (info hides at {info_hide_sec:.1f}s, clean hold={item_media_dur - info_hide_sec:.1f}s)"
            )
            cursor += item_media_dur

        # 3. Clean Black CTA End-Card Beat (ZERO post-outro SFX)
        outro_start = cursor
        outro_dt = _build_safe_zone_drawtext_filters(
            text_dir,
            card_type="outro",
            width=width,
            height=height,
            duration_sec=outro_dur,
            subline=cta_line,
            prefix="outro",
        )
        outro_mp4 = work_dir / "card_99_outro.mp4"
        _render_black_title_card(outro_dt, outro_dur, outro_mp4, width, height)
        segments.append(outro_mp4)
        srt_cues.append((cursor, cursor + outro_dur, f"Follow for more! {cta_line}"))
        cursor += outro_dur

        # Sanity assert: intro ALWAYS first, outro ALWAYS last, zero SFX at/after outro start
        assert segments[0].name == "card_00_intro.mp4", "Intro card MUST be first!"
        assert segments[-1].name == "card_99_outro.mp4", "Outro card MUST be last!"
        sfx_events = [(t, p) for t, p in sfx_events if t < outro_start - 0.15]

        final_mp4 = out_dir / "final_video.mp4"
        log(
            f"Muxing {len(segments)} cards ({cursor:.1f}s: intro 0-{intro_dur:.1f}s, "
            f"items {intro_dur:.1f}-{outro_start:.1f}s, outro {outro_start:.1f}-{cursor:.1f}s) | "
            f"voiceover=none | real-audio clips={len(audio_windows)} | "
            f"BGM={bgm_path.name if bgm_path else 'synth'} | SFX={len(sfx_events)} (0 post-outro)..."
        )
        _mux_visual_short_with_bgm_and_sfx(
            segments,
            bgm_path,
            sfx_events,
            audio_windows,
            cursor,
            final_mp4,
            outro_start_sec=outro_start,
            mastered_voice_wav=None,
        )

        sync_check = verify_audio_matches_video(final_mp4, max_drift_sec=0.5)
        log(f"Audio/video sync check: {sync_check}")
        if not sync_check["ok"]:
            raise RuntimeError(f"Audio ended before video! Sync check failed: {sync_check}")

        # Full required metadata (zero skipped sections)
        lines = [
            f"Chosen Topic: {listicle['chosen_topic']}",
            f"Clickable Title: {listicle['video_title']}",
            f"3-Second Hook: {listicle['hook_3s']}",
            "",
        ]
        for it in items:
            lines.append(f"#{it['rank']} {it['name']} — {it['fact']} [{it['visual_cue']}]")
        lines += [
            "",
            f"Ending Takeaway (loops into hook): {listicle['ending_takeaway']}",
            f"Comment Question: {listicle['comment_question']}",
            f"CTA: {listicle['outro_cta']}",
            f"Hashtags: {' '.join(listicle['hashtags'])}",
        ]
        description = "\n".join(lines).strip()
        publish_at_utc = _compute_publish_at_utc(publish_at_hour_wat, publish_delay_minutes)
        thumb_pick = _pick_next_unused_thumbnail(history, out_dir)
        thumb_path = thumb_pick["output_path"]
        publish_label = _format_publish_label(publish_at_utc)
        srt_path = _write_srt_file(out_dir / "subtitles.srt", srt_cues)
        youtube_tags = _build_youtube_tags(
            listicle["chosen_topic"],
            listicle["video_title"],
            item_names=[it["name"] for it in items],
            hashtags=listicle["hashtags"],
            extra_tags=_parse_extra_tags(extra_tags or os.getenv("EXTRA_TAGS", "")),
            is_short=True,
        )
        chosen_cat = _choose_youtube_category_id(listicle["chosen_topic"], listicle["video_title"], category_id)
        chosen_lang = (language or os.getenv("VIDEO_LANGUAGE", "en")).strip() or "en"
        chosen_playlist = _resolve_playlist_name(listicle["chosen_topic"], playlist_name or os.getenv("PLAYLIST_NAME", ""))
        pinned_comment = cta_line or listicle.get("comment_question") or "Which one was your favorite?"
        _write_growth_pack(
            out_dir,
            title=listicle["video_title"],
            tags=youtube_tags,
            category_id=chosen_cat,
            language=chosen_lang,
            playlist_name=chosen_playlist,
            pinned_comment=pinned_comment,
            srt_path=srt_path,
            thumb_message=thumb_pick["message"],
            publish_label=publish_label,
            is_short=True,
        )
        (out_dir / "metadata.txt").write_text(
            f"TITLE: {listicle['video_title']}\n"
            f"VOICE: none (music + black name cards + clean visuals)\n"
            f"CATEGORY ID: {chosen_cat}\n"
            f"LANGUAGE: {chosen_lang}\n"
            f"PLAYLIST: {chosen_playlist}\n"
            f"TAGS ({len(youtube_tags)}): {', '.join(youtube_tags)}\n"
            f"PINNED COMMENT: {pinned_comment}\n"
            f"SUBTITLES: {srt_path.name if srt_path else 'none'}\n"
            f"BGM: {bgm_path.name if bgm_path else 'synth'}\n"
            f"THUMBNAIL: {thumb_pick['message']}\n"
            f"SCHEDULED PUBLISH: {publish_label}\n\n"
            f"DESCRIPTION:\n{description}\n",
            encoding="utf-8",
        )

        # Persist history so the next run is guaranteed unique (including non-reused thumbnails!)
        if not test_offline:
            history["used_topics"].append(listicle["chosen_topic"])
            history["used_titles"].append(listicle["video_title"])
            history["used_items"].extend(i["name"] for i in items)
            history["used_urls"] = list(used_urls)
            history["used_thumbnails"].extend(thumb_pick["record_keys"])
            history["last_bgm_id"] = bgm_id
            _save_history(history_path, history)

        if skip_upload or test_offline:
            log(f"Skipping YouTube upload (--skip-upload / --test-offline). Planned publish: {publish_label}")
            return {
                "status": "rendered",
                "mode": "visual_listicle",
                "topic": listicle["chosen_topic"],
                "title": listicle["video_title"],
                "video": str(final_mp4),
                "voice": "none",
                "categoryId": chosen_cat,
                "language": chosen_lang,
                "playlist": chosen_playlist,
                "tagsCount": len(youtube_tags),
                "tags": youtube_tags,
                "subtitles": str(srt_path) if srt_path else "",
                "pinned_comment": pinned_comment,
                "bgm": bgm_path.name if bgm_path else "synth",
                "thumbnail_status": thumb_pick["status"],
                "thumbnails_remaining": thumb_pick["remaining_after"],
                "clips_with_real_audio": len(audio_windows),
                "duration_sec": round(cursor, 2),
                "planned_publish_at": publish_at_utc,
                "sync": sync_check,
            }

        token = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
        if not token:
            raise RuntimeError(
                "YOUTUBE_TOKEN_JSON is missing in GitHub Secrets. Add it or run with skip_upload=true."
            )
        log(f"Uploading '{listicle['video_title']}' to YouTube ({len(youtube_tags)} tags, cat={chosen_cat}, lang={chosen_lang}) -> scheduled for {publish_label}...")
        upload = upload_to_youtube(
            final_mp4,
            listicle["video_title"],
            description,
            youtube_tags,
            token,
            notify_subscribers=notify_subscribers,
            publish_at_utc=publish_at_utc,
            thumbnail_path=thumb_path,
            category_id=chosen_cat,
            language=chosen_lang,
            srt_path=srt_path,
            pinned_comment=pinned_comment,
            playlist_name=chosen_playlist,
            out_dir=out_dir,
            history=history,
        )
        if not test_offline:
            _save_history(history_path, history)
        log(f"Uploaded cleanly: {upload}")
        return {
            "status": "uploaded",
            "mode": "visual_listicle",
            "upload": upload,
            "thumbnail_status": thumb_pick["status"],
            "thumbnails_remaining": thumb_pick["remaining_after"],
            "sync": sync_check,
        }


def run_pipeline(
    video_format: str,
    topic: str,
    out_dir: Path,
    dry_run: bool,
    skip_upload: bool,
    notify_subscribers: bool,
    test_offline: bool,
    bgm_arg: str = "auto",
    history_path: Path = DEFAULT_HISTORY_PATH,
    publish_at_hour_wat: int | None = None,
    publish_delay_minutes: int = 60,
    voice: str | None = None,
    speed: float | None = None,
    extra_tags: str = "",
    language: str = "en",
    playlist_name: str = "",
    category_id: str = "auto",
    remake_top_topic: bool = False,
) -> dict[str, Any]:
    if video_format == "short":
        return run_visual_short_pipeline(
            topic=topic,
            out_dir=out_dir,
            dry_run=dry_run,
            skip_upload=skip_upload,
            notify_subscribers=notify_subscribers,
            test_offline=test_offline,
            bgm_arg=bgm_arg,
            history_path=history_path,
            publish_at_hour_wat=publish_at_hour_wat,
            publish_delay_minutes=publish_delay_minutes,
            voice=voice,
            speed=speed,
            extra_tags=extra_tags,
            language=language,
            playlist_name=playlist_name,
            category_id=category_id,
            remake_top_topic=remake_top_topic,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    is_short = False
    width, height = 1920, 1080
    chosen_voice, chosen_speed = normalize_voice_and_speed(voice, speed)
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    history = _load_history(history_path)

    if not topic:
        topic = _pick_unique_topic("long", history, api_key, test_offline, remake_top=remake_top_topic)

    bgm_path, bgm_id = _select_short_bgm(topic, bgm_arg, last_bgm_id=history.get("last_bgm_id", ""))
    log(
        f"Starting LONG pipeline | topic='{topic}' | size={width}x{height} | "
        f"voice={chosen_voice} speed={chosen_speed:.2f} | bgm={bgm_path.name if bgm_path else 'ambient'} ({LONGFORM_BGM_DB}dB ducked)"
    )

    if test_offline:
        script = _build_offline_test_script(topic, video_format)
    else:
        script = generate_script_with_gemini(topic, video_format, api_key)

    (out_dir / "blueprint.json").write_text(json.dumps(script, indent=2), encoding="utf-8")
    total_scenes = sum(len(ch["scenes"]) for ch in script["chapters"])
    log(f"Script ready: '{script['video_title']}' ({len(script['chapters'])} beats/chapters, {total_scenes} scenes)")

    if dry_run:
        log("Dry-run complete — blueprint saved to output/blueprint.json.")
        return {
            "status": "dry-run",
            "title": script["video_title"],
            "chapters": len(script["chapters"]),
            "scenes": total_scenes,
            "voice": chosen_voice,
            "speed": chosen_speed,
        }

    pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
    pexels_key = os.getenv("PEXELS_API_KEY", "").strip()
    unsplash_key = os.getenv("UNSPLASH_ACCESS_KEY", "").strip()
    coverr_key = os.getenv("COVERR_API_KEY", "").strip()
    freesound_key = os.getenv("FREESOUND_API_KEY", "").strip()

    with tempfile.TemporaryDirectory(prefix="yt_auto_") as tmp:
        work_dir = Path(tmp)
        media_dir = work_dir / "media"
        sfx_dir = work_dir / "sfx"
        used_urls: set[str] = set(history.get("used_urls", []))
        segments: list[Path] = []
        beat_audio_and_pauses: list[tuple[Path, int]] = []
        sfx_events: list[tuple[float, Path]] = []
        chapter_times: list[tuple[float, str]] = []
        longform_srt_cues: list[tuple[float, float, str]] = []
        elapsed = 0.0
        scene_idx = 0
        total_beats = len(script["chapters"])

        for ch_idx, ch in enumerate(script["chapters"], start=1):
            chapter_times.append((elapsed, ch["chapter_title"]))
            scenes = ch["scenes"]
            beat_caption_text = " ".join(sc.get("caption_text") or sc["narration"] for sc in scenes).strip()
            beat_tts_text = " ".join(sc.get("tts_text") or sc["narration"] for sc in scenes).strip()
            is_reveal = bool(ch.get("is_major_reveal"))
            pause_ms = clamp_pause_ms(ch.get("pause_after_ms", 0), is_major_reveal=is_reveal)
            if ch_idx == total_beats:
                pause_ms = 0

            beat_wav = work_dir / f"beat_{ch_idx:02d}.wav"
            if test_offline:
                beat_dur = round(max(2.0, 1.8 * len(scenes)), 2)
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", f"sine=frequency=220:duration={beat_dur}",
                        "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(beat_wav),
                    ],
                    check=True,
                    timeout=30,
                )
                engine = f"offline-tone({chosen_voice}@{chosen_speed:.2f})"
            else:
                _, beat_dur, engine = synthesize_beat_voiceover(
                    tts_text=beat_tts_text,
                    caption_text=beat_caption_text,
                    out_wav=beat_wav,
                    voice=chosen_voice,
                    speed=chosen_speed,
                    beat_label=f"beat {ch_idx}/{total_beats} '{ch['chapter_title']}'",
                    log_fn=log,
                )

            beat_audio_and_pauses.append((beat_wav, pause_ms))
            log(
                f"  Beat {ch_idx}/{total_beats} '{ch['chapter_title']}': voice={chosen_voice} speed={chosen_speed:.2f} "
                f"dur={beat_dur:.2f}s pause_after={pause_ms}ms ({'reveal' if is_reveal else 'normal'}) [{engine}]"
            )

            # Distribute the beat's seamless spoken duration proportionally across its visual scenes
            word_weights = [max(1, len((sc.get("caption_text") or sc["narration"]).split())) for sc in scenes]
            total_w = sum(word_weights) or 1
            for s_pos, (sc, wt) in enumerate(zip(scenes, word_weights)):
                scene_idx += 1
                is_last_in_beat = s_pos == len(scenes) - 1
                sc_dur = beat_dur * (wt / total_w)
                if is_last_in_beat and pause_ms > 0:
                    sc_dur += pause_ms / 1000.0
                sc_dur = max(0.8, round(sc_dur, 3))
                sc_caption = sc.get("caption_text") or sc["narration"]
                sc_cues = build_weighted_caption_cues(sc_caption, min(sc_dur, beat_dur * (wt / total_w)), words_per_cue=5)

                media: dict[str, Any] | None = None
                if not test_offline:
                    media = fetch_best_visual_media(
                        [sc["visual_cue"]],
                        media_dir,
                        used_urls=used_urls,
                        pixabay_api_key=pixabay_key,
                        pexels_api_key=pexels_key,
                        unsplash_api_key=unsplash_key,
                        coverr_api_key=coverr_key,
                        required_subject=sc["visual_cue"],
                        topic_context=script["chosen_topic"],
                        prefer_vertical=False,
                    )
                if not media:
                    media = _generate_fallback_backdrop(media_dir / f"bg_{scene_idx:03d}.png", width, height, scene_idx)
                else:
                    log(
                        f"    -> scene {scene_idx} media: {media['source']}:{media['media_type']} "
                        f"score={media.get('relevance_score', 0):.2f} '{str(media.get('title') or '')[:50]}'"
                    )

                if sc.get("sfx_music_cue"):
                    sfx_info = fetch_best_sfx(sc["sfx_music_cue"], sfx_dir, freesound_api_key=freesound_key)
                    if sfx_info.get("path"):
                        sfx_events.append((elapsed + 0.08, Path(sfx_info["path"])))

                seg_mp4 = work_dir / f"seg_{scene_idx:03d}.mp4"
                _render_silent_visual_scene(
                    media=media,
                    cues=sc_cues,
                    on_screen_text=sc.get("on_screen_text", ""),
                    duration_sec=sc_dur,
                    out_mp4=seg_mp4,
                    width=width,
                    height=height,
                    is_short=is_short,
                    scene_index=scene_idx,
                    work_dir=work_dir,
                )
                segments.append(seg_mp4)
                seg_dur_real = probe_stream_duration(seg_mp4, "v:0") or sc_dur
                sc_text = str(sc.get("caption_text") or sc.get("narration") or "").strip()
                if sc_text:
                    longform_srt_cues.append((elapsed, elapsed + seg_dur_real, sc_text))
                elapsed += seg_dur_real

        # Stitch full beats with controlled tight pauses (150-250ms / 300-400ms), then apply STUDIO VOCAL CHAIN
        raw_vo_wav = work_dir / "voice_stitched_raw.wav"
        mastered_vo_wav = work_dir / "voice_mastered.wav"
        _, vo_total_raw = concat_beats_with_pauses(beat_audio_and_pauses, raw_vo_wav)
        apply_studio_vocal_chain(raw_vo_wav, mastered_vo_wav)
        vo_mastered_dur = probe_stream_duration(mastered_vo_wav, "a:0") or vo_total_raw
        log(f"Studio vocal chain applied: raw={vo_total_raw:.2f}s mastered={vo_mastered_dur:.2f}s (voice={chosen_voice}, speed={chosen_speed:.2f})")

        final_mp4 = out_dir / "final_video.mp4"
        total_video_dur = max(elapsed, vo_mastered_dur)
        log(
            f"Muxing {len(segments)} scenes ({total_video_dur:.1f}s) with mastered Kokoro voice + "
            f"BGM={bgm_path.name if bgm_path else 'ambient'} ({LONGFORM_BGM_DB}dB ducked) + {len(sfx_events)} Wikimedia SFX..."
        )
        _mux_longform_studio_master(
            segments=segments,
            mastered_voice_wav=mastered_vo_wav,
            bgm_path=bgm_path,
            sfx_events=sfx_events,
            total_dur=total_video_dur,
            out_mp4=final_mp4,
            bgm_db=LONGFORM_BGM_DB,
        )

        sync_check = verify_audio_matches_video(final_mp4, max_drift_sec=0.5)
        log(f"Audio/video sync check: {sync_check}")
        if not sync_check["ok"]:
            raise RuntimeError(f"Audio ended before video! Sync check failed: {sync_check}")

        thumb_pick = _pick_next_unused_thumbnail(history, out_dir)
        thumb_path = thumb_pick["output_path"]

        description = _build_description(script, chapter_times)
        publish_at_utc = _compute_publish_at_utc(publish_at_hour_wat, publish_delay_minutes)
        publish_label = _format_publish_label(publish_at_utc)
        srt_path = _write_srt_file(out_dir / "subtitles.srt", longform_srt_cues)
        youtube_tags = _build_youtube_tags(
            script["chosen_topic"],
            script["video_title"],
            item_names=[ch["chapter_title"] for ch in script["chapters"]],
            hashtags=script["hashtags"],
            extra_tags=_parse_extra_tags(extra_tags or os.getenv("EXTRA_TAGS", "")),
            is_short=False,
        )
        chosen_cat = _choose_youtube_category_id(script["chosen_topic"], script["video_title"], category_id)
        chosen_lang = (language or os.getenv("VIDEO_LANGUAGE", "en")).strip() or "en"
        chosen_playlist = _resolve_playlist_name(script["chosen_topic"], playlist_name or os.getenv("PLAYLIST_NAME", ""))
        pinned_comment = script.get("comment_question") or "What stood out most to you in this video?"
        _write_growth_pack(
            out_dir,
            title=script["video_title"],
            tags=youtube_tags,
            category_id=chosen_cat,
            language=chosen_lang,
            playlist_name=chosen_playlist,
            pinned_comment=pinned_comment,
            srt_path=srt_path,
            thumb_message=thumb_pick["message"],
            publish_label=publish_label,
            is_short=False,
        )
        (out_dir / "metadata.txt").write_text(
            f"TITLE: {script['video_title']}\n"
            f"VOICE: kokoro:{chosen_voice} (speed={chosen_speed:.2f})\n"
            f"CATEGORY ID: {chosen_cat}\n"
            f"LANGUAGE: {chosen_lang}\n"
            f"PLAYLIST: {chosen_playlist}\n"
            f"TAGS ({len(youtube_tags)}): {', '.join(youtube_tags)}\n"
            f"PINNED COMMENT: {pinned_comment}\n"
            f"SUBTITLES: {srt_path.name if srt_path else 'none'}\n"
            f"BGM: {bgm_path.name if bgm_path else 'ambient'} ({LONGFORM_BGM_DB}dB ducked)\n"
            f"THUMBNAIL: {thumb_pick['message']}\n"
            f"SCHEDULED PUBLISH: {publish_label}\n\n"
            f"DESCRIPTION:\n{description}\n",
            encoding="utf-8",
        )

        if not test_offline:
            history["used_topics"].append(script["chosen_topic"])
            history["used_titles"].append(script["video_title"])
            history["used_urls"] = list(used_urls)
            history["used_thumbnails"].extend(thumb_pick["record_keys"])
            history["last_bgm_id"] = bgm_id
            _save_history(history_path, history)

        if skip_upload or test_offline:
            log(f"Skipping YouTube upload (--skip-upload / --test-offline). Planned publish: {publish_label}")
            return {
                "status": "rendered",
                "topic": script["chosen_topic"],
                "voice": f"kokoro:{chosen_voice}@{chosen_speed:.2f}",
                "video": str(final_mp4),
                "categoryId": chosen_cat,
                "language": chosen_lang,
                "playlist": chosen_playlist,
                "tagsCount": len(youtube_tags),
                "tags": youtube_tags,
                "subtitles": str(srt_path) if srt_path else "",
                "pinned_comment": pinned_comment,
                "thumbnail_status": thumb_pick["status"],
                "thumbnails_remaining": thumb_pick["remaining_after"],
                "planned_publish_at": publish_at_utc,
                "sync": sync_check,
            }

        token = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
        if not token:
            raise RuntimeError(
                "YOUTUBE_TOKEN_JSON is missing in GitHub Secrets. Add it or run with skip_upload=true."
            )
        log(f"Uploading '{script['video_title']}' to YouTube ({len(youtube_tags)} tags, cat={chosen_cat}, lang={chosen_lang}) -> scheduled for {publish_label}...")
        upload = upload_to_youtube(
            final_mp4,
            script["video_title"],
            description,
            youtube_tags,
            token,
            notify_subscribers=notify_subscribers,
            publish_at_utc=publish_at_utc,
            thumbnail_path=thumb_path,
            category_id=chosen_cat,
            language=chosen_lang,
            srt_path=srt_path,
            pinned_comment=pinned_comment,
            playlist_name=chosen_playlist,
            out_dir=out_dir,
            history=history,
        )
        if not test_offline:
            _save_history(history_path, history)
        log(f"Uploaded cleanly: {upload}")
        return {
            "status": "uploaded",
            "upload": upload,
            "thumbnail_status": thumb_pick["status"],
            "thumbnails_remaining": thumb_pick["remaining_after"],
            "sync": sync_check,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="Direct YouTube automation pipeline (no Modal required).")
    parser.add_argument("--format", choices=("short", "long"), default="short")
    parser.add_argument("--topic", default="")
    parser.add_argument("--bgm", default="auto", help="Shorts background music: auto, 1, 2, 3, 4, or file path")
    parser.add_argument("--extra-tags", default="", help="Comma-separated extra YouTube tags to include first")
    parser.add_argument("--language", default="en", help="YouTube video & audio language code (e.g. en, es, fr)")
    parser.add_argument("--playlist", default="", help="Optional YouTube playlist name (blank = auto by niche)")
    parser.add_argument("--category-id", default="auto", help="YouTube categoryId override (auto picks by topic)")
    parser.add_argument("--remake-top-topic", action="store_true", help="Iterate a fresh sequel from top_topics")
    parser.add_argument("--history", default=str(DEFAULT_HISTORY_PATH), help="JSON history file preventing duplicate videos")
    parser.add_argument("--out", default="output")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-upload", action="store_true")
    parser.add_argument("--notify-subscribers", default="false")
    parser.add_argument(
        "--publish-at-hour-wat",
        type=int,
        default=None,
        help="Target YouTube publish hour (0-23) in Africa/Lagos (WAT, UTC+1)",
    )
    parser.add_argument(
        "--publish-delay-minutes",
        type=int,
        default=60,
        help="Minutes ahead to schedule publishAt when no target hour is set (0 = private unscheduled)",
    )
    parser.add_argument("--voice", default="", help="Kokoro voice ID (e.g. am_michael, bm_george, af_heart)")
    parser.add_argument("--speed", type=float, default=None, help="Kokoro speech speed (1.02 - 1.05 recommended)")
    parser.add_argument("--test-offline", action="store_true")
    args = parser.parse_args()

    notify = str(args.notify_subscribers).strip().lower() == "true"
    result = run_pipeline(
        video_format=args.format,
        topic=args.topic.strip(),
        out_dir=Path(args.out),
        dry_run=args.dry_run,
        skip_upload=args.skip_upload,
        notify_subscribers=notify,
        test_offline=args.test_offline,
        bgm_arg=args.bgm.strip(),
        history_path=Path(args.history),
        publish_at_hour_wat=args.publish_at_hour_wat,
        publish_delay_minutes=args.publish_delay_minutes,
        voice=args.voice.strip() or None,
        speed=args.speed,
        extra_tags=args.extra_tags.strip(),
        language=args.language.strip() or "en",
        playlist_name=args.playlist.strip(),
        category_id=args.category_id.strip() or "auto",
        remake_top_topic=bool(args.remake_top_topic),
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
