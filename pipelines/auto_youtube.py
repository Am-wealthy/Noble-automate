#!/usr/bin/env python3
"""Direct YouTube Automation Pipeline (No Modal required).

Runs cleanly on GitHub Actions (free Ubuntu runner) or locally.

Formats:
  - `--format short` (Visual Top-5 Countdown Short — NO voiceover script needed):
      1. Bold intro title card (e.g., "5 MOST EXPENSIVE PLACES IN THE WORLD")
      2. 5 HD visual cards (#5 -> #1) — ALL video sources checked FIRST
         (NASA -> Wikimedia -> Pixabay -> Pexels), falling back to smoothly
         animated high-res images (Ken Burns zoom) when no video exists.
      3. Item rank, bold name, and short educational fact fade in slowly.
      4. Final card: "FOLLOW FOR MORE".
      5. Audio: one continuous track from the 4 uploaded background music MP3s
         + subtle Wikimedia Commons SFX at each reveal (no gaps or seams).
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
import re
import secrets
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from open_media_fetcher import fetch_best_sfx, fetch_best_visual_media  # noqa: E402
from voiceover_guard import (  # noqa: E402
    clamp_cues_to_audio_duration,
    probe_stream_duration,
    synthesize_reliable_voiceover,
    verify_audio_matches_video,
)

DEFAULT_TOPICS_SHORT = (
    "5 Most Expensive Places in the World",
    "5 Most Beautiful Animals on Earth",
    "5 Rarest Animals Almost Gone Forever",
    "5 Deepest Places in the Ocean",
    "5 Largest Megastructures Ever Built",
    "5 Fastest Animals on the Planet",
    "5 Most Incredible Natural Wonders on Earth",
    "5 Strangest Glowing Creatures in the Deep Sea",
    "5 Tallest Waterfalls Hidden Around the World",
    "5 Most Dangerous Roads Ever Built",
    "5 Oldest Living Trees Still Alive Today",
    "5 Most Colorful Landscapes That Look Fake",
    "5 Biggest Volcano Eruptions in Human History",
    "5 Smallest Countries You Can Walk Across",
    "5 Most Amazing Bird Migrations on Earth",
    "5 Most Mysterious Underwater Ruins",
    "5 Highest Bridges Above the Clouds",
    "5 Most Extreme Deserts on the Planet",
    "5 Weirdest Weather Phenomena Ever Filmed",
    "5 Most Extraordinary Coral Reefs on Earth",
    "5 Largest Caves Big Enough for Weather Inside",
    "5 Most Intelligent Animals Besides Humans",
    "5 Abandoned Cities Reclaimed by Nature",
    "5 Most Powerful Telescopes Looking Into Space",
)

DEFAULT_TOPICS_LONG = (
    "How Apollo 11 Landed on the Moon With Less Memory Than a Smartwatch",
    "How One Tiny Software Bug Cost $440 Million in 45 Minutes",
    "How a Jet Engine Compresses Air at 30,000 Feet",
    "Why Ships Made of Heavy Steel Never Sink",
    "How GPS Satellites Know Your Exact Spot on Earth",
    "How Underwater Fiber Cables Carry the Whole Internet",
    "How Skyscrapers Survive Massive Earthquakes Without Falling",
    "How Noise-Canceling Headphones Erase Sound With More Sound",
    "How Lightning Actually Forms Inside a Storm Cloud",
    "How Submarines Dive Thousands of Feet and Come Back Up",
    "How the Panama Canal Lifts Giant Ships Over Mountains",
    "How Satellites Stay in Orbit Without Falling to Earth",
    "How Suspension Bridges Hold Thousands of Tons Over Water",
    "How Nuclear Submarines Run for Years Without Refueling",
    "How MRI Machines See Inside Your Body Without X-Rays",
    "How Deep-Sea Animals Survive Crushing Ocean Pressure",
)

# Exact 4 user-uploaded background music tracks for Shorts
SHORT_BGM_TRACKS = (
    {
        "id": "1",
        "path": REPO_ROOT / "public" / "assets" / "aistudio" / "sub_clair-music-background-631831_97cf04e9.mp3",
        "label": "Upbeat Warm Groove (places, luxury, travel, cities)",
        "keywords": ("expensive", "luxury", "rich", "billion", "city", "cities", "place", "places", "island", "house", "hotel", "travel", "gold", "country", "countries"),
    },
    {
        "id": "2",
        "path": REPO_ROOT / "public" / "assets" / "aistudio" / "alex-morgan-background-music-545525_4eb9fcfd.mp3",
        "label": "Uplifting Acoustic Nature (animals, oceans, wonders)",
        "keywords": ("beautiful", "animal", "animals", "bird", "ocean", "sea", "nature", "forest", "wonder", "wonders", "colorful", "wildlife", "reef", "tree", "waterfall"),
    },
    {
        "id": "3",
        "path": REPO_ROOT / "public" / "assets" / "aistudio" / "arpmedia-piano-background-music-577850_44cd9d48.mp3",
        "label": "Emotional Minimalist Piano (rare, endangered, small in number)",
        "keywords": ("rare", "rarest", "endangered", "extinct", "small in number", "disappearing", "almost gone", "last", "fewest", "abandoned", "mystery", "ruins", "deepest"),
    },
    {
        "id": "4",
        "path": REPO_ROOT / "public" / "assets" / "aistudio" / "nastelbom-background-music-617066_4cfc10ed.mp3",
        "label": "Modern Clean Plucks (science, megastructures, speed, space)",
        "keywords": ("fast", "fastest", "largest", "biggest", "tallest", "space", "planet", "mega", "building", "science", "tech", "fact", "record", "bridge", "telescope", "volcano"),
    },
)

DEFAULT_VOICE = "en-US-AndrewMultilingualNeural"
SHORT_VOICE = "en-US-ChristopherNeural"
FPS = 30
XFADE_COMP_SEC = 0.0  # concat pipeline keeps exact scene-locked audio duration

LISTICLE_INTRO_SEC = 3.0   # exact 3-second hook intro
LISTICLE_ITEM_SEC = 6.0    # hold each item visual for 6 seconds before switching to the next
LISTICLE_OUTRO_SEC = 3.2   # looping takeaway + comment prompt + FOLLOW FOR MORE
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
                    "last_bgm_id": str(raw.get("last_bgm_id", "")),
                }
        except Exception:
            pass
    return {"used_topics": [], "used_titles": [], "used_items": [], "used_urls": [], "last_bgm_id": ""}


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
            "last_bgm_id": str(history.get("last_bgm_id", "")),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        history_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception as exc:
        log(f"  [history] could not save history: {exc}")


def _gemini_models() -> tuple[str, ...]:
    env_model = os.getenv("GEMINI_MODEL", "").strip()
    return tuple(
        dict.fromkeys(
            [m for m in (env_model, "gemini-3.8-flash", "gemini-helium", "gemini-3.5-flash-lite") if m]
        )
    )


def _pick_unique_topic(video_format: str, history: dict[str, Any], api_key: str, test_offline: bool) -> str:
    """Pick a completely fresh, interesting topic never used in prior runs."""
    used_norm = {re.sub(r"[^a-z0-9]+", " ", t.lower()).strip() for t in history.get("used_topics", []) + history.get("used_titles", [])}
    pool = DEFAULT_TOPICS_SHORT if video_format == "short" else DEFAULT_TOPICS_LONG

    # Try Gemini fresh topic invention first during real runs so videos stay endlessly diverse!
    if api_key and not test_offline:
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=api_key)
            avoid = "\n".join(f"- {t}" for t in history.get("used_topics", [])[-25:]) or "- (none yet)"
            if video_format == "short":
                style_hint = (
                    "Invent ONE super fascinating, curiosity-sparking '5 Most ...' or '5 ...' visual countdown topic "
                    "about extraordinary places, rare/beautiful animals, ocean mysteries, mega-engineering, extreme nature, "
                    "space wonders, or record-breaking world facts that viewers love watching with HD video."
                )
            else:
                style_hint = (
                    "Invent ONE gripping, deeply curious educational documentary topic explaining how something "
                    "extraordinary works or happened (engineering, space, nature, history, science, technology)."
                )
            prompt = (
                f"{style_hint}\n"
                f"STRICT RULE: Do NOT repeat or closely resemble ANY of these previously used topics:\n{avoid}\n"
                'Return ONLY JSON: {"topic": "One clear short topic line"}'
            )
            for model_name in _gemini_models():
                try:
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(response_mime_type="application/json"),
                    )
                    candidate = re.sub(r"\s+", " ", str(_parse_json_object(resp.text or "").get("topic") or "")).strip()
                    norm_c = re.sub(r"[^a-z0-9]+", " ", candidate.lower()).strip()
                    if candidate and len(candidate) >= 12 and norm_c not in used_norm:
                        return candidate
                except Exception as exc:
                    if "404" in str(exc) or "NOT_FOUND" in str(exc):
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
    """Generate a strict-format Long-Form script using Gemini (every required rule, zero duplication)."""
    from google import genai
    from google.genai import types

    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing. Add it in GitHub Settings -> Secrets and variables -> Actions.")

    client = genai.Client(api_key=api_key)
    prompt = f"""Write ONE completely original Long-Form YouTube documentary script strictly about: "{topic}"

REQUIREMENTS (include EVERY single item, do NOT skip or duplicate anything):
1. Chosen Topic: lock 100% onto "{topic}" from first word to last — never drift, ramble, or repeat a point.
2. Clickable Title: short, clear title with the main topic keyword.
3. Thumbnail Idea (Long-Form): simple high-contrast visual concept + 2-3 bold words.
4. 5-Second Hook: 1 punchy sentence delivering the title's promise + strongest [VISUAL] cue right away.
5. Script & Matching Visuals (FAST 4-SECOND PACING):
   - 5 distinct chapters, 4 short fast scenes per chapter (20 unique scenes total).
   - Every scene is ~4 seconds: change the visual or camera action every 4 seconds!
   - Pair EVERY spoken line with an exact concrete `visual_cue` (for NASA/Wikimedia/Pixabay/Pexels video search), crisp 2-5 word `on_screen_text`, and subtle `sfx_music_cue`.
   - Explain every idea so simply a child can understand it while delivering real value.
   - Zero fluff, zero filler, zero repeated sentences or visuals.
6. Use the Curiosity Gap (Open Loops): tease a surprising payoff early so viewers watch to the end.
7. Ending & Comment Prompt: 1-sentence main takeaway + 1 easy question to boost comments.
8. Hashtags: 3-5 specific hashtags matching the exact topic.

Return ONLY valid JSON (no markdown fences, no commentary):
{{
  "chosen_topic": "{topic}",
  "video_title": "Short clickable title under 65 chars with main keyword",
  "thumbnail_idea": {{"visual": "High-contrast visual concept", "words": "2-3 BOLD WORDS"}},
  "hook_5s": "1 punchy sentence delivering the title promise + strongest [VISUAL]",
  "ending_takeaway": "1-sentence main takeaway",
  "comment_question": "1 easy question to boost comments",
  "hashtags": ["#TopicTag1", "#TopicTag2", "#TopicTag3"],
  "chapters": [
    {{
      "chapter_title": "Short Chapter Title",
      "scenes": [
        {{
          "narration": "Direct, simple spoken sentence (10-16 words for fast ~4s pacing).",
          "visual_cue": "Exact searchable visual/B-roll subject",
          "on_screen_text": "2-5 WORD HIGHLIGHT",
          "sfx_music_cue": "whoosh or rumble or chime or tick"
        }}
      ]
    }}
  ]
}}"""

    last_err = ""
    for model_name in _gemini_models():
        for attempt in range(1, 3):
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                    ),
                )
                data = _parse_json_object(resp.text or "")
                chapters = data.get("chapters") or []
                if not chapters or not any(ch.get("scenes") for ch in chapters):
                    raise ValueError("Gemini returned zero scenes.")
                return _normalize_script(data, topic, video_format)
            except Exception as exc:
                err_str = str(exc)
                last_err = f"{model_name} attempt {attempt}: {err_str[:180]}"
                log(f"  [script] retry after error: {last_err}")
                if "404" in err_str or "NOT_FOUND" in err_str or "no longer available" in err_str:
                    break

    raise RuntimeError(f"Script generation failed: {last_err}")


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
            narration = re.sub(r"\s+", " ", str(sc.get("narration") or "")).strip()
            if not narration:
                continue
            scenes_out.append(
                {
                    "narration": narration,
                    "visual_cue": re.sub(r"\s+", " ", str(sc.get("visual_cue") or topic)).strip()[:100],
                    "on_screen_text": re.sub(r"\s+", " ", str(sc.get("on_screen_text") or "")).strip()[:40],
                    "sfx_music_cue": re.sub(r"\s+", " ", str(sc.get("sfx_music_cue") or "whoosh")).strip()[:40],
                }
            )
        if scenes_out:
            chapters_out.append(
                {
                    "chapter_title": re.sub(r"\s+", " ", str(ch.get("chapter_title") or f"Part {ch_idx}")).strip(),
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

    hook_val = str(data.get("hook_5s") or data.get("hook") or chapters_out[0]["scenes"][0]["narration"]).strip()
    return {
        "format": video_format,
        "chosen_topic": str(data.get("chosen_topic") or topic).strip(),
        "video_title": raw_title,
        "thumbnail_idea": thumb,
        "hook": hook_val,
        "hook_5s": hook_val,
        "ending_takeaway": str(data.get("ending_takeaway") or "").strip(),
        "comment_question": str(data.get("comment_question") or "What should we explain next?").strip(),
        "hashtags": _normalize_hashtags(data.get("hashtags"), topic),
        "chapters": chapters_out,
    }


def _build_offline_test_script(topic: str, video_format: str) -> dict[str, Any]:
    """Deterministic 2-scene script ONLY used for local --test-offline FFmpeg verification."""
    return {
        "format": video_format,
        "chosen_topic": topic,
        "video_title": f"{topic[:55]} #Shorts" if video_format == "short" else topic[:65],
        "thumbnail_idea": {"visual": "Bold rocket engine flame cutaway", "words": "PURE PHYSICS"},
        "hook": "A rocket leaves Earth by throwing hot gas backward as fast as possible.",
        "ending_takeaway": "Every push backward creates an equal push upward.",
        "comment_question": "Which machine should we break down next?",
        "hashtags": ["#Rockets", "#Science", "#HowItWorks"],
        "chapters": [
            {
                "chapter_title": "How It Works",
                "scenes": [
                    {
                        "narration": "A rocket leaves Earth by throwing hot gas backward as fast as possible.",
                        "visual_cue": "rocket launch flames",
                        "on_screen_text": "EQUAL AND OPPOSITE",
                        "sfx_music_cue": "whoosh",
                    },
                    {
                        "narration": "That massive push downward shoves the entire rocket straight up toward space.",
                        "visual_cue": "space rocket rising",
                        "on_screen_text": "THRUST LIFTS OFF",
                        "sfx_music_cue": "impact",
                    },
                ],
            }
        ],
    }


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


def generate_visual_listicle_with_gemini(
    topic: str,
    api_key: str,
    avoid_items: list[str] | None = None,
) -> dict[str, Any]:
    """Generate a unique visual Top-5 Countdown Short following every rule (zero duplication, 6s pacing, looping ending)."""
    from google import genai
    from google.genai import types

    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing. Add it in GitHub Settings -> Secrets and variables -> Actions.")

    client = genai.Client(api_key=api_key)
    avoid_block = ""
    if avoid_items:
        avoid_list = ", ".join(dict.fromkeys(x for x in avoid_items[-40:] if x))
        if avoid_list:
            avoid_block = f"\nNEVER reuse any of these previously featured items: {avoid_list}\n"

    prompt = f"""Create ONE completely original visual YouTube Short countdown (NO voiceover clutter, smooth 6-second holds per item) strictly about: "{topic}"
{avoid_block}
STRICT ACCURACY & ON-TOPIC RULES (NEVER violate these):
- EVERY single item MUST literally belong to "{topic}" (e.g., if the topic is places, ONLY real famous geographic places; if animals, ONLY real named animal species; never mix categories or drift off-topic).
- EVERY single item MUST be a REAL, well-known, visually recognizable subject that has real photographs on Wikipedia/Wikimedia Commons.
- `name` and `canonical_name` MUST match the exact real-world place/animal/landmark/object (NEVER invent names or swap in something else).
- Every `search_queries` entry MUST contain the EXACT `canonical_name` (NO generic queries like "beautiful place", "tropical island", "nature video", or "luxury travel" — those cause wrong videos!).
- Provide `must_match_terms`: 1-2 short identifying keywords from `canonical_name` that MUST appear in a video or photo's title/tags/description to prove it really shows this exact item.
- Provide `forbidden_terms`: 0-3 homonym trap words to reject if relevant (e.g. for "Monaco" -> ["monaco car", "monaco shirt"]; otherwise []).

REQUIRED ELEMENTS (do NOT skip or duplicate ANY element):
1. Chosen Topic: 1 clear line locked onto "{topic}".
2. Clickable Title: short, clear title containing the main topic keyword.
3. 3-Second Hook: 1 punchy sentence stating the topic + strongest [VISUAL] cue right away.
4. Script & Matching Visuals (6-SECOND PACING):
   - Exactly 5 UNIQUE real items counted down #5 -> #1 (save the most surprising/impressive for #1).
   - Every item stays on screen 6 seconds with a brand-new HD visual & camera action!
   - Each item MUST have:
     * `name`: crisp 1-4 words (easy for a child to read)
     * `canonical_name`: exact Wikipedia/official name of that exact place/species/object
     * `must_match_terms`: 1-2 exact words proving a clip/photo is truly this item
     * `forbidden_terms`: optional list of trap words to reject
     * `fact`: short 5-10 word TRUE educational fact about that exact item (zero fluff, never repeated)
     * `visual_cue`: exact `[VISUAL / B-ROLL]` subject to show on screen
     * `on_screen_text`: 2-4 bold highlight words
     * `sfx_cue`: subtle sound effect cue (`whoosh`, `chime`, `boom`, `splash`, `wind`, etc.)
     * `search_queries`: 3 exact search queries ALL containing `canonical_name`
5. Ending & Comment Prompt:
   - `ending_takeaway`: 1 short sentence main takeaway written so it loops smoothly back into `hook_3s`!
   - `comment_question`: 1 easy question to spark comments.
   - Final screen CTA is always `"FOLLOW FOR MORE"`.
6. Hashtags: 3-5 specific hashtags matching the exact topic.

Return ONLY valid JSON (no markdown fences, no commentary):
{{
  "chosen_topic": "{topic}",
  "video_title": "Short clickable title under 65 chars with main keyword",
  "intro_title": "2 short bold uppercase lines separated by \\n",
  "hook_3s": "1 punchy sentence stating the topic + strongest [VISUAL] right away",
  "ending_takeaway": "1-sentence takeaway that loops smoothly back into hook_3s",
  "comment_question": "1 easy question to spark comments",
  "hashtags": ["#Tag1", "#Tag2", "#Tag3", "#Shorts"],
  "items": [
    {{
      "rank": 5,
      "name": "Bora Bora",
      "canonical_name": "Bora Bora",
      "must_match_terms": ["Bora Bora"],
      "forbidden_terms": [],
      "fact": "Volcanic island surrounded by a turquoise barrier reef",
      "visual_cue": "Aerial view of Bora Bora lagoon and Mount Otemanu",
      "on_screen_text": "TURQUOISE LAGOON",
      "search_queries": ["Bora Bora", "Bora Bora lagoon", "Bora Bora Mount Otemanu"],
      "sfx_cue": "whoosh"
    }}
  ]
}}"""

    last_err = ""
    for model_name in _gemini_models():
        for attempt in range(1, 3):
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                    ),
                )
                data = _parse_json_object(resp.text or "")
                normalized = _normalize_listicle(data, topic)
                return _verify_listicle_with_gemini(normalized, topic, client, model_name)
            except Exception as exc:
                err_str = str(exc)
                last_err = f"{model_name} attempt {attempt}: {err_str[:180]}"
                log(f"  [listicle] retry after error: {last_err}")
                if "404" in err_str or "NOT_FOUND" in err_str or "no longer available" in err_str:
                    break

    raise RuntimeError(f"Listicle generation failed: {last_err}")


def _verify_listicle_with_gemini(
    listicle: dict[str, Any],
    topic: str,
    client: Any,
    model_name: str,
) -> dict[str, Any]:
    """Quick second-pass fact/context audit to replace any off-topic item or wrong name before media search."""
    from google.genai import types

    compact_items = [
        {
            "rank": i["rank"],
            "name": i["name"],
            "canonical_name": i.get("canonical_name", i["name"]),
            "fact": i["fact"],
            "search_queries": i["search_queries"],
        }
        for i in listicle["items"]
    ]
    audit_prompt = f"""Audit this Top-5 listicle STRICTLY for topic accuracy and exactness.
Topic: "{topic}"
Items: {json.dumps(compact_items, ensure_ascii=False)}

Check every single item:
1. Does `name` literally belong to "{topic}"? (If NO, replace it with a real famous iconic item that 100% belongs.)
2. Is `canonical_name` the exact Wikipedia article name for that real place/animal/object?
3. Is `fact` strictly true for that exact named item?
4. Do ALL `search_queries` include `canonical_name` (zero generic filler queries)?

Return ONLY JSON: {{"ok": true, "items": [...]}} using the exact same item schema (include `must_match_terms`, `forbidden_terms`, `visual_cue`, `on_screen_text`, `sfx_cue`, `search_queries`). If everything is already accurate, return {{"ok": true, "items": []}}."""
    try:
        resp = client.models.generate_content(
            model=model_name,
            contents=audit_prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        verdict = _parse_json_object(resp.text or "")
        revised = verdict.get("items") or []
        if isinstance(revised, list) and len(revised) >= 3:
            merged = {**listicle, "items": revised}
            checked = _normalize_listicle(merged, topic)
            log(f"  [audit] revised listicle to stay 100% on topic '{topic}'")
            return checked
        log(f"  [audit] all {len(listicle['items'])} items verified on-topic for '{topic}'")
    except Exception as exc:
        log(f"  [audit] skipped secondary check ({str(exc)[:80]})")
    return listicle


def _normalize_listicle(data: dict[str, Any], topic: str) -> dict[str, Any]:
    raw_items = data.get("items") or []
    items_out: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for idx, raw in enumerate(raw_items):
        name = re.sub(r"\s+", " ", str(raw.get("name") or "")).strip()[:36]
        name_key = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
        if not name or not name_key or name_key in seen_names:
            continue
        seen_names.add(name_key)
        canonical_name = re.sub(r"\s+", " ", str(raw.get("canonical_name") or name)).strip()[:52]
        fact = re.sub(r"\s+", " ", str(raw.get("fact") or "")).strip()[:76]
        visual_cue = re.sub(r"\s+", " ", str(raw.get("visual_cue") or canonical_name)).strip()[:100]
        on_screen_text = re.sub(r"\s+", " ", str(raw.get("on_screen_text") or name)).strip()[:36]

        raw_must = raw.get("must_match_terms")
        if isinstance(raw_must, list):
            must_match_terms = [re.sub(r"\s+", " ", str(x)).strip()[:40] for x in raw_must if str(x).strip()][:3]
        else:
            must_match_terms = []

        raw_forbid = raw.get("forbidden_terms")
        if isinstance(raw_forbid, list):
            forbidden_terms = [re.sub(r"\s+", " ", str(x)).strip()[:40] for x in raw_forbid if str(x).strip()][:4]
        else:
            forbidden_terms = []

        # Keep queries STRICTLY anchored to the exact name/canonical_name — NEVER broad topic fallbacks!
        primary_lower = canonical_name.lower()
        name_lower = name.lower()
        base_name_lower = name.split(",", 1)[0].strip().lower()
        anchored_queries: list[str] = [canonical_name, name]
        for q in (raw.get("search_queries") or []):
            qc = re.sub(r"\s+", " ", str(q or "")).strip()[:80]
            if not qc:
                continue
            ql = qc.lower()
            if primary_lower in ql or name_lower in ql or (len(base_name_lower) >= 4 and base_name_lower in ql):
                anchored_queries.append(qc)
        deduped_queries = list(dict.fromkeys(q for q in anchored_queries if q))[:4]

        items_out.append(
            {
                "rank": int(raw.get("rank") or (5 - idx)),
                "name": name,
                "canonical_name": canonical_name,
                "must_match_terms": must_match_terms,
                "forbidden_terms": forbidden_terms,
                "fact": fact,
                "visual_cue": visual_cue,
                "on_screen_text": on_screen_text,
                "search_queries": deduped_queries,
                "sfx_cue": re.sub(r"\s+", " ", str(raw.get("sfx_cue") or "whoosh")).strip()[:32],
            }
        )
        if len(items_out) >= 5:
            break
    if len(items_out) < 3:
        raise ValueError("Gemini returned fewer than 3 unique listicle items.")

    # Ensure clean countdown order: N..1
    items_out.sort(key=lambda x: x["rank"], reverse=True)
    for pos, item in enumerate(items_out):
        item["rank"] = len(items_out) - pos

    raw_title = re.sub(r"\s+", " ", str(data.get("video_title") or topic)).strip()
    if "#shorts" not in raw_title.lower():
        raw_title = f"{raw_title[:82].strip()} #Shorts"

    intro_raw = str(data.get("intro_title") or topic).strip().upper()
    intro_lines = [ln.strip() for ln in intro_raw.replace("\\n", "\n").splitlines() if ln.strip()]
    if len(intro_lines) == 1:
        words = intro_lines[0].split()
        mid = max(1, (len(words) + 1) // 2)
        intro_lines = [" ".join(words[:mid]), " ".join(words[mid:])] if len(words) > 3 else intro_lines
    intro_title = "\n".join(intro_lines[:2])

    tags = _normalize_hashtags(data.get("hashtags"), topic)
    if "#shorts" not in {t.lower() for t in tags}:
        if len(tags) >= 5:
            tags[-1] = "#Shorts"
        else:
            tags.append("#Shorts")

    hook_3s = re.sub(r"\s+", " ", str(data.get("hook_3s") or data.get("hook") or f"Look closely at {topic}.")).strip()
    ending_takeaway = re.sub(
        r"\s+",
        " ",
        str(data.get("ending_takeaway") or f"And that is why {topic.lower()} still amazes everyone — just like #5."),
    ).strip()

    return {
        "format": "short",
        "mode": "visual_listicle",
        "chosen_topic": str(data.get("chosen_topic") or topic).strip(),
        "video_title": raw_title,
        "intro_title": intro_title,
        "hook_3s": hook_3s,
        "pacing_sec": LISTICLE_ITEM_SEC,
        "ending_takeaway": ending_takeaway,
        "outro_cta": "FOLLOW FOR MORE",
        "comment_question": str(data.get("comment_question") or "Which one surprised you the most?").strip(),
        "hashtags": tags,
        "items": items_out,
    }


def _build_offline_listicle(topic: str) -> dict[str, Any]:
    """Deterministic Top-5 visual listicle ONLY used for local --test-offline FFmpeg verification."""
    return _normalize_listicle(
        {
            "chosen_topic": topic,
            "video_title": topic,
            "intro_title": "5 MOST EXPENSIVE\nPLACES IN THE WORLD",
            "comment_question": "Which one would you visit first?",
            "hashtags": ["#ExpensivePlaces", "#Top5", "#WorldFacts", "#Shorts"],
            "items": [
                {
                    "rank": 5,
                    "name": "Monaco",
                    "fact": "About 1 in 3 residents here is a millionaire",
                    "search_queries": ["Monaco harbor luxury", "Monaco skyline"],
                    "sfx_cue": "whoosh",
                },
                {
                    "rank": 4,
                    "name": "The One, Bel Air",
                    "fact": "Mega mansion with 21 bedrooms and 5 pools",
                    "search_queries": ["luxury mansion pool", "Bel Air home"],
                    "sfx_cue": "chime",
                },
                {
                    "rank": 3,
                    "name": "Villa Leopolda",
                    "fact": "Historic French Riviera estate valued near $750M",
                    "search_queries": ["French Riviera villa", "Mediterranean palace"],
                    "sfx_cue": "whoosh",
                },
                {
                    "rank": 2,
                    "name": "Antilia, Mumbai",
                    "fact": "27-story private tower home worth about $2 billion",
                    "search_queries": ["Mumbai skyscraper tower", "modern skyscraper night"],
                    "sfx_cue": "boom",
                },
                {
                    "rank": 1,
                    "name": "Buckingham Palace",
                    "fact": "775 royal rooms valued above $4.9 billion",
                    "search_queries": ["Buckingham Palace London", "royal palace architecture"],
                    "sfx_cue": "chime",
                },
            ],
        },
        topic,
    )


def _wrap_title_lines(text: str, max_chars: int = 22) -> str:
    words = text.strip().split()
    if not words:
        return ""
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        if len(cur) + 1 + len(w) <= max_chars:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return "\\N".join(_escape_ass(ln) for ln in lines[:2])


def _write_listicle_ass(
    ass_path: Path,
    card_type: str,
    width: int,
    height: int,
    duration_sec: float,
    title: str = "",
    rank: int = 0,
    total_items: int = 5,
    fact: str = "",
    subline: str = "",
) -> None:
    """Write slow fade-in ASS graphics for intro, countdown item, or FOLLOW FOR MORE outro."""
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Kicker,DejaVu Sans,46,&H0015CCFA,&H0015CCFA,&H00000000,&HAA000000,-1,0,0,0,100,100,4,0,1,3,2,5,50,50,0,1
Style: Intro,DejaVu Sans,70,&H00FFFFFF,&H00FFFFFF,&H00000000,&HBB000000,-1,0,0,0,100,100,1,0,1,5,3,5,48,48,0,1
Style: Rank,DejaVu Sans,94,&H0015CCFA,&H0015CCFA,&H00000000,&HBB000000,-1,0,0,0,100,100,2,0,1,5,3,2,80,80,535,1
Style: Name,DejaVu Sans,76,&H00FFFFFF,&H00FFFFFF,&H00000000,&HBB000000,-1,0,0,0,100,100,1,0,1,5,3,2,64,64,420,1
Style: Fact,DejaVu Sans,43,&H00F1F5F9,&H00F1F5F9,&H00000000,&HAA000000,0,0,0,0,100,100,0,0,1,3,2,2,80,80,305,1
Style: TopCounter,DejaVu Sans,34,&H00E2E8F0,&H00E2E8F0,&H00000000,&H99000000,-1,0,0,0,100,100,3,0,1,2,1,8,60,60,120,1
Style: Outro,DejaVu Sans,84,&H00FFFFFF,&H00FFFFFF,&H00000000,&HBB000000,-1,0,0,0,100,100,2,0,1,5,3,5,60,60,0,1
Style: OutroSub,DejaVu Sans,42,&H0015CCFA,&H0015CCFA,&H00000000,&HAA000000,-1,0,0,0,100,100,0,0,1,3,2,5,80,80,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    end_t = _format_ass_time(duration_sec)
    events: list[str] = []

    if card_type == "intro":
        lines = [_escape_ass(ln) for ln in title.splitlines() if ln.strip()]
        intro_text = "\\N".join(lines[:2])
        events.append(
            f"Dialogue: 1,0:00:00.00,{end_t},Kicker,,0,0,0,,{{\\pos({width // 2},760)\\fad(450,300)}}TOP {total_items}\n"
        )
        events.append(
            f"Dialogue: 2,0:00:00.12,{end_t},Intro,,0,0,0,,{{\\pos({width // 2},960)\\fad(650,350)}}{intro_text}\n"
        )
    elif card_type == "item":
        name_wrapped = _wrap_title_lines(title.upper(), max_chars=20)
        fact_esc = _escape_ass(fact)
        if subline:
            events.append(
                f"Dialogue: 1,0:00:00.00,{end_t},TopCounter,,0,0,0,,{{\\fad(350,250)}}{_escape_ass(subline.upper())}\n"
            )
        events.append(
            f"Dialogue: 2,0:00:00.10,{end_t},Rank,,0,0,0,,{{\\fad(550,350)}}#{rank}\n"
        )
        events.append(
            f"Dialogue: 3,0:00:00.22,{end_t},Name,,0,0,0,,{{\\fad(800,350)}}{name_wrapped}\n"
        )
        if fact_esc:
            fact_start = _format_ass_time(min(0.85, duration_sec * 0.25))
            events.append(
                f"Dialogue: 3,{fact_start},{end_t},Fact,,0,0,0,,{{\\fad(900,350)}}{fact_esc}\n"
            )
    else:  # outro
        events.append(
            f"Dialogue: 2,0:00:00.10,{end_t},Outro,,0,0,0,,{{\\pos({width // 2},890)\\fad(700,450)}}FOLLOW FOR MORE\n"
        )
        if subline:
            sub_start = _format_ass_time(min(0.55, duration_sec * 0.25))
            events.append(
                f"Dialogue: 2,{sub_start},{end_t},OutroSub,,0,0,0,,{{\\pos({width // 2},1060)\\fad(800,450)}}{_escape_ass(subline)}\n"
            )

    ass_path.write_text(header + "".join(events), encoding="utf-8")


def _render_listicle_visual_card(
    media: dict[str, Any],
    ass_path: Path,
    card_type: str,
    duration_sec: float,
    out_mp4: Path,
    width: int,
    height: int,
    card_index: int,
) -> bool:
    """Render one 1080x1920@30fps visual card keeping original video sound when available.
    Returns True if the rendered card carries real source video audio."""
    safe_dur = max(1.0, round(duration_sec, 3))
    frames = max(30, int(round(safe_dur * FPS)))
    ass_escaped = _escape_ffmpeg_filter_path(ass_path)
    media_path = Path(media["path"])
    is_video = media.get("media_type") == "video"
    keep_source_audio = is_video and _has_audio_stream(media_path)

    if card_type in ("intro", "outro"):
        scrim = f"drawbox=x=0:y=0:w={width}:h={height}:color=black@0.48:t=fill"
    else:
        scrim_bands = []
        steps = 10
        start_y = int(height * 0.48)
        band_h = max(1, (height - start_y) // steps)
        for i in range(steps):
            alpha = 0.06 + 0.055 * i
            by = start_y + i * band_h
            bh = height - by if i == steps - 1 else band_h
            scrim_bands.append(f"drawbox=x=0:y={by}:w={width}:h={bh}:color=black@{alpha:.3f}:t=fill")
        scrim = ",".join(scrim_bands)

    fade_out_st = max(0.2, safe_dur - 0.32)
    polish = (
        f"eq=contrast=1.04:saturation=1.08,{scrim},"
        f"ass='{ass_escaped}',"
        f"fade=t=in:st=0:d=0.28,fade=t=out:st={fade_out_st:.3f}:d=0.30,"
        f"setsar=1,format=yuv420p"
    )

    if is_video:
        inputs = ["-stream_loop", "-1", "-i", str(media_path)]
        v_chain = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={FPS},trim=0:{safe_dur:.3f},setpts=PTS-STARTPTS,"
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
        v_chain = (
            f"[0:v]scale={up_w}:{up_h}:force_original_aspect_ratio=increase,"
            f"crop={up_w}:{up_h},"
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
    subprocess.run(cmd, check=True)
    return keep_source_audio


def _mux_visual_short_with_bgm_and_sfx(
    segments: list[Path],
    bgm_path: Path | None,
    sfx_events: list[tuple[float, Path]],
    audio_windows: list[tuple[float, float]],
    total_dur: float,
    out_mp4: Path,
) -> None:
    """Concatenate visual cards preserving real clip audio, ducking BGM cleanly during clips with sound, and layering Wikimedia SFX."""
    safe_total = max(1.0, round(total_dur, 3))
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
        list_file = Path(fh.name)
        for seg in segments:
            esc = str(seg.resolve()).replace("'", "'\\''")
            fh.write(f"file '{esc}'\n")
    try:
        inputs: list[str] = ["-f", "concat", "-safe", "0", "-i", str(list_file)]
        # Input 0 carries both concatenated video AND per-card real original audio (or silence)
        audio_parts: list[str] = [
            f"[0:a]aresample=48000:async=1:first_pts=0,"
            f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"atrim=0:{safe_total:.3f},asetpts=PTS-STARTPTS[clipaudio]"
        ]
        mix_labels: list[str] = ["[clipaudio]"]
        fade_out_st = max(0.3, safe_total - 1.4)

        # Smoothly duck BGM underneath any card that has real original video sound
        if audio_windows:
            cond = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in audio_windows)
            bgm_vol_filter = f"volume='if({cond},0.32,0.82)':eval=frame"
        else:
            bgm_vol_filter = "volume=0.82"

        if bgm_path and bgm_path.is_file():
            inputs.extend(["-stream_loop", "-1", "-i", str(bgm_path)])
            audio_parts.append(
                f"[1:a]aresample=48000:async=1:first_pts=0,"
                f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"atrim=0:{safe_total:.3f},asetpts=PTS-STARTPTS,"
                f"{bgm_vol_filter},afade=t=in:st=0:d=0.60,afade=t=out:st={fade_out_st:.3f}:d=1.40[bgm]"
            )
            mix_labels.append("[bgm]")
        else:
            inputs.extend(["-f", "lavfi", "-i", f"sine=frequency=110:duration={safe_total:.3f}"])
            audio_parts.append(
                f"[1:a]aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"volume=0.06,afade=t=in:st=0:d=0.5,afade=t=out:st={fade_out_st:.3f}:d=1.2[bgm]"
            )
            mix_labels.append("[bgm]")

        next_idx = 2
        for s_i, (start_sec, sfx_file) in enumerate(sfx_events):
            if not sfx_file.is_file() or start_sec >= safe_total - 0.15:
                continue
            delay_ms = max(0, int(round(start_sec * 1000)))
            inputs.extend(["-i", str(sfx_file)])
            lbl = f"sfx{s_i}"
            audio_parts.append(
                f"[{next_idx}:a]aresample=48000:async=1:first_pts=0,"
                f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"atrim=0:2.2,asetpts=PTS-STARTPTS,volume=0.28,adelay={delay_ms}|{delay_ms},"
                f"apad=whole_dur={safe_total:.3f},atrim=0:{safe_total:.3f}[{lbl}]"
            )
            mix_labels.append(f"[{lbl}]")
            next_idx += 1

        audio_parts.append(
            f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=0:normalize=0,"
            f"loudnorm=I=-16:TP=-1.5:LRA=11,atrim=0:{safe_total:.3f}[aout]"
        )

        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                *inputs,
                "-filter_complex", ";".join(audio_parts),
                "-map", "0:v", "-map", "[aout]",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS),
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-t", f"{safe_total:.3f}",
                "-movflags", "+faststart",
                str(out_mp4),
            ],
            check=True,
        )
    finally:
        list_file.unlink(missing_ok=True)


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
    subprocess.run(cmd, check=True)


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


def upload_to_youtube(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    token_json_str: str,
    notify_subscribers: bool = False,
    publish_at_utc: str = "",
) -> dict[str, Any]:
    from google.auth.transport.requests import Request as GoogleRequest
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    info = json.loads(token_json_str)
    if not isinstance(info, dict):
        raise RuntimeError("YOUTUBE_TOKEN_JSON must be a valid JSON object.")
    creds = Credentials.from_authorized_user_info(info, scopes=["https://www.googleapis.com/auth/youtube.upload"])
    if not creds.valid and creds.refresh_token:
        creds.refresh(GoogleRequest())

    youtube = build("youtube", "v3", credentials=creds)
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
            "tags": [t.lstrip("#") for t in tags[:10]],
            "categoryId": "27",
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
    result: dict[str, Any] = {
        "id": resp.get("id"),
        "url": f"https://youtu.be/{resp.get('id')}",
        "privacyStatus": "private",
    }
    if publish_at_utc:
        result["publishAt"] = publish_at_utc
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
) -> dict[str, Any]:
    """Build a unique visual Top-5 Countdown Short (6s pacing, real clip audio + ducked BGM + Wikimedia SFX)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    width, height = 1080, 1920
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    history = _load_history(history_path)

    if not topic:
        topic = _pick_unique_topic("short", history, api_key, test_offline)

    bgm_path, bgm_id = _select_short_bgm(topic, bgm_arg, last_bgm_id=history.get("last_bgm_id", ""))
    log(f"Starting VISUAL SHORT pipeline | topic='{topic}' | size={width}x{height} | pacing=6.0s/item")
    log(f"  Selected background music: {bgm_path.name if bgm_path else 'FFmpeg ambient fallback'}")

    if test_offline:
        listicle = _build_offline_listicle(topic)
    else:
        listicle = generate_visual_listicle_with_gemini(topic, api_key, avoid_items=history.get("used_items", []))

    (out_dir / "blueprint.json").write_text(json.dumps(listicle, indent=2), encoding="utf-8")
    items = listicle["items"]
    log(f"Listicle ready: '{listicle['video_title']}' ({len(items)} unique items -> FOLLOW FOR MORE)")

    if dry_run:
        log("Dry-run complete — blueprint saved to output/blueprint.json.")
        return {"status": "dry-run", "title": listicle["video_title"], "items": len(items), "bgm": bgm_path.name if bgm_path else ""}

    pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
    pexels_key = os.getenv("PEXELS_API_KEY", "").strip()
    freesound_key = os.getenv("FREESOUND_API_KEY", "").strip()

    with tempfile.TemporaryDirectory(prefix="yt_short_") as tmp:
        work_dir = Path(tmp)
        media_dir = work_dir / "media"
        sfx_dir = work_dir / "sfx"
        used_urls: set[str] = set(history.get("used_urls", []))
        segments: list[Path] = []
        sfx_events: list[tuple[float, Path]] = []
        audio_windows: list[tuple[float, float]] = []

        item_media_list: list[dict[str, Any]] = []
        for idx, item in enumerate(items, start=1):
            media: dict[str, Any] | None = None
            if not test_offline:
                alt_names = [item["canonical_name"]] if item.get("canonical_name") and item["canonical_name"] != item["name"] else []
                media = fetch_best_visual_media(
                    item["search_queries"],
                    media_dir,
                    used_urls=used_urls,
                    pixabay_api_key=pixabay_key,
                    pexels_api_key=pexels_key,
                    required_subject=item["name"],
                    alternate_names=alt_names,
                    must_match_terms=item.get("must_match_terms"),
                    forbidden_terms=item.get("forbidden_terms"),
                    topic_context=listicle["chosen_topic"],
                )
            if not media:
                media = _generate_fallback_backdrop(media_dir / f"item_bg_{idx:02d}.png", width, height, idx)
                log(f"  Item #{item['rank']} '{item['name']}': fallback_bg (no exact-match video or image passed gate)")
            else:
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
            item_media_list.append(media)

        # Update saved blueprint with the exact verified media match per item
        (out_dir / "blueprint.json").write_text(json.dumps(listicle, indent=2), encoding="utf-8")

        real_media = [m for m in item_media_list if m.get("source") != "fallback_bg"]
        intro_bg = next((m for m in reversed(item_media_list) if m.get("source") != "fallback_bg"), item_media_list[-1])
        outro_bg = real_media[0] if real_media else item_media_list[0]

        intro_dur = 2.0 if test_offline else LISTICLE_INTRO_SEC
        item_dur = 2.8 if test_offline else LISTICLE_ITEM_SEC
        outro_dur = 2.2 if test_offline else LISTICLE_OUTRO_SEC

        cursor = 0.0
        # 1. 3-second intro hook card
        intro_ass = work_dir / "card_intro.ass"
        _write_listicle_ass(
            intro_ass,
            card_type="intro",
            width=width,
            height=height,
            duration_sec=intro_dur,
            title=listicle["intro_title"],
            total_items=len(items),
        )
        intro_mp4 = work_dir / "card_00_intro.mp4"
        intro_has_audio = _render_listicle_visual_card(intro_bg, intro_ass, "intro", intro_dur, intro_mp4, width, height, 0)
        if intro_has_audio:
            audio_windows.append((cursor, cursor + intro_dur))
        segments.append(intro_mp4)
        intro_sfx = fetch_best_sfx("whoosh", sfx_dir, freesound_api_key=freesound_key)
        if intro_sfx.get("path"):
            sfx_events.append((0.05, Path(intro_sfx["path"])))
        cursor += intro_dur

        # 2. Countdown item cards (#5 -> #1, exact 6s pacing)
        for idx, (item, media) in enumerate(zip(items, item_media_list), start=1):
            card_ass = work_dir / f"card_{idx:02d}.ass"
            _write_listicle_ass(
                card_ass,
                card_type="item",
                width=width,
                height=height,
                duration_sec=item_dur,
                title=item["name"],
                rank=item["rank"],
                total_items=len(items),
                fact=item["fact"],
                subline=listicle["chosen_topic"],
            )
            card_mp4 = work_dir / f"card_{idx:02d}.mp4"
            has_a = _render_listicle_visual_card(media, card_ass, "item", item_dur, card_mp4, width, height, idx)
            if has_a:
                audio_windows.append((cursor, cursor + item_dur))
                log(f"    -> keeping real video audio on #{item['rank']} '{item['name']}'")
            segments.append(card_mp4)

            sfx_info = fetch_best_sfx(item.get("sfx_cue") or "whoosh", sfx_dir, freesound_api_key=freesound_key)
            if sfx_info.get("path"):
                sfx_events.append((cursor + 0.08, Path(sfx_info["path"])))
            cursor += item_dur

        # 3. Outro card ("FOLLOW FOR MORE" + comment prompt)
        outro_ass = work_dir / "card_outro.ass"
        _write_listicle_ass(
            outro_ass,
            card_type="outro",
            width=width,
            height=height,
            duration_sec=outro_dur,
            subline=listicle["comment_question"],
        )
        outro_mp4 = work_dir / "card_99_outro.mp4"
        outro_has_audio = _render_listicle_visual_card(outro_bg, outro_ass, "outro", outro_dur, outro_mp4, width, height, 99)
        if outro_has_audio:
            audio_windows.append((cursor, cursor + outro_dur))
        segments.append(outro_mp4)
        outro_sfx = fetch_best_sfx("chime", sfx_dir, freesound_api_key=freesound_key)
        if outro_sfx.get("path"):
            sfx_events.append((cursor + 0.08, Path(outro_sfx["path"])))
        cursor += outro_dur

        final_mp4 = out_dir / "final_video.mp4"
        log(
            f"Muxing {len(segments)} cards ({cursor:.1f}s) | real-audio clips={len(audio_windows)} | "
            f"BGM={bgm_path.name if bgm_path else 'synth'} | SFX={len(sfx_events)}..."
        )
        _mux_visual_short_with_bgm_and_sfx(segments, bgm_path, sfx_events, audio_windows, cursor, final_mp4)

        sync_check = verify_audio_matches_video(final_mp4, max_drift_sec=0.5)
        log(f"Audio/video sync check: {sync_check}")
        if not sync_check["ok"]:
            raise RuntimeError(f"Audio ended before video! Sync check failed: {sync_check}")

        # Full required metadata blueprint (zero skipped items!)
        lines = [
            f"Chosen Topic: {listicle['chosen_topic']}",
            f"Clickable Title: {listicle['video_title']}",
            f"3-Second Hook: {listicle['hook_3s']}",
            "",
            "Script & Matching Visuals (6s pacing):",
        ]
        for item in items:
            lines.append(
                f"  #{item['rank']} {item['name']} — {item['fact']} "
                f"[VISUAL / B-ROLL: {item.get('visual_cue', item['name'])}] "
                f"[ON-SCREEN TEXT: {item.get('on_screen_text', item['name'])}] "
                f"[SFX / MUSIC: {item.get('sfx_cue', 'whoosh')}]"
            )
        lines.extend([
            "",
            f"Ending Takeaway (loops into hook): {listicle['ending_takeaway']}",
            f"Comment Question: {listicle['comment_question']}",
            f"CTA: {listicle['outro_cta']}",
            f"Hashtags: {' '.join(listicle['hashtags'])}",
        ])
        description = "\n".join(lines).strip()
        publish_at_utc = _compute_publish_at_utc(publish_at_hour_wat, publish_delay_minutes)
        publish_label = _format_publish_label(publish_at_utc)
        (out_dir / "metadata.txt").write_text(
            f"TITLE: {listicle['video_title']}\n"
            f"BGM: {bgm_path.name if bgm_path else 'synth'}\n"
            f"SCHEDULED PUBLISH: {publish_label}\n\n"
            f"DESCRIPTION:\n{description}\n",
            encoding="utf-8",
        )

        # Persist history so the next run is guaranteed unique
        if not test_offline:
            history["used_topics"].append(listicle["chosen_topic"])
            history["used_titles"].append(listicle["video_title"])
            history["used_items"].extend(i["name"] for i in items)
            history["used_urls"] = list(used_urls)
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
                "bgm": bgm_path.name if bgm_path else "synth",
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
        log(f"Uploading '{listicle['video_title']}' to YouTube -> scheduled for {publish_label}...")
        upload = upload_to_youtube(
            final_mp4,
            listicle["video_title"],
            description,
            listicle["hashtags"],
            token,
            notify_subscribers=notify_subscribers,
            publish_at_utc=publish_at_utc,
        )
        log(f"Uploaded cleanly: {upload}")
        return {"status": "uploaded", "mode": "visual_listicle", "upload": upload, "sync": sync_check}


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
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    is_short = False
    width, height = 1920, 1080
    voice = DEFAULT_VOICE
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    history = _load_history(history_path)

    if not topic:
        topic = _pick_unique_topic("long", history, api_key, test_offline)

    log(f"Starting LONG pipeline | topic='{topic}' | size={width}x{height}")

    if test_offline:
        script = _build_offline_test_script(topic, video_format)
    else:
        script = generate_script_with_gemini(topic, video_format, api_key)

    (out_dir / "blueprint.json").write_text(json.dumps(script, indent=2), encoding="utf-8")
    total_scenes = sum(len(ch["scenes"]) for ch in script["chapters"])
    log(f"Script ready: '{script['video_title']}' ({len(script['chapters'])} chapters, {total_scenes} scenes)")

    if dry_run:
        log("Dry-run complete — blueprint saved to output/blueprint.json.")
        return {"status": "dry-run", "title": script["video_title"], "scenes": total_scenes}

    pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
    pexels_key = os.getenv("PEXELS_API_KEY", "").strip()
    freesound_key = os.getenv("FREESOUND_API_KEY", "").strip()

    with tempfile.TemporaryDirectory(prefix="yt_auto_") as tmp:
        work_dir = Path(tmp)
        media_dir = work_dir / "media"
        sfx_dir = work_dir / "sfx"
        used_urls: set[str] = set(history.get("used_urls", []))
        segments: list[Path] = []
        chapter_times: list[tuple[float, str]] = []
        elapsed = 0.0
        scene_idx = 0

        for ch in script["chapters"]:
            chapter_times.append((elapsed, ch["chapter_title"]))
            for sc in ch["scenes"]:
                scene_idx += 1
                narration = sc["narration"]
                vo_mp3 = work_dir / f"vo_{scene_idx:03d}.mp3"

                if test_offline:
                    dur = 2.4
                    subprocess.run(
                        [
                            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                            "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
                            "-ar", "48000", "-ac", "2", str(vo_mp3),
                        ],
                        check=True,
                    )
                    words = narration.split()
                    step = dur / max(1, (len(words) + 3) // 4)
                    cues = [
                        (i * step, min(dur, (i + 1) * step), " ".join(words[i * 4 : (i + 1) * 4]))
                        for i in range((len(words) + 3) // 4)
                    ]
                    engine = "offline-tone"
                else:
                    cues, dur, engine = asyncio.run(
                        synthesize_reliable_voiceover(
                            text=narration,
                            out_mp3=vo_mp3,
                            preferred_voice=voice,
                            rate="+0%",
                            pitch="+0Hz",
                            log_fn=log,
                        )
                    )

                log(f"  Scene {scene_idx}/{total_scenes}: audio={dur:.2f}s ({engine})")

                media: dict[str, Any] | None = None
                if not test_offline:
                    media = fetch_best_visual_media(
                        [sc["visual_cue"]],
                        media_dir,
                        used_urls=used_urls,
                        pixabay_api_key=pixabay_key,
                        pexels_api_key=pexels_key,
                        required_subject=sc["visual_cue"],
                        topic_context=script["chosen_topic"],
                    )
                if not media:
                    media = _generate_fallback_backdrop(media_dir / f"bg_{scene_idx:03d}.png", width, height, scene_idx)
                else:
                    log(
                        f"    -> media match: {media['source']}:{media['media_type']} "
                        f"score={media.get('relevance_score', 0):.2f} '{str(media.get('title') or '')[:50]}'"
                    )

                sfx_path: Path | None = None
                if test_offline:
                    sfx_info = fetch_best_sfx(sc.get("sfx_music_cue") or "whoosh", sfx_dir)
                    sfx_path = Path(sfx_info["path"]) if sfx_info.get("path") else None
                elif sc.get("sfx_music_cue"):
                    sfx_info = fetch_best_sfx(sc["sfx_music_cue"], sfx_dir, freesound_api_key=freesound_key)
                    sfx_path = Path(sfx_info["path"]) if sfx_info.get("path") else None

                seg_mp4 = work_dir / f"seg_{scene_idx:03d}.mp4"
                _render_scene_segment(
                    media=media,
                    voice_mp3=vo_mp3,
                    sfx_path=sfx_path,
                    cues=cues,
                    on_screen_text=sc.get("on_screen_text", ""),
                    duration_sec=dur,
                    out_mp4=seg_mp4,
                    width=width,
                    height=height,
                    is_short=is_short,
                    scene_index=scene_idx,
                    work_dir=work_dir,
                )
                segments.append(seg_mp4)
                elapsed += probe_stream_duration(seg_mp4, "") or dur

        final_mp4 = out_dir / "final_video.mp4"
        log(f"Concatenating {len(segments)} scenes into {final_mp4}...")
        _concat_segments(segments, final_mp4)

        sync_check = verify_audio_matches_video(final_mp4, max_drift_sec=0.5)
        log(f"Audio/video sync check: {sync_check}")
        if not sync_check["ok"]:
            raise RuntimeError(f"Audio ended before video! Sync check failed: {sync_check}")

        _create_thumbnail(out_dir / "thumbnail.png", script["thumbnail_idea"]["words"], final_mp4)

        description = _build_description(script, chapter_times)
        publish_at_utc = _compute_publish_at_utc(publish_at_hour_wat, publish_delay_minutes)
        publish_label = _format_publish_label(publish_at_utc)
        (out_dir / "metadata.txt").write_text(
            f"TITLE: {script['video_title']}\n"
            f"THUMBNAIL IDEA: {script['thumbnail_idea']['visual']} | WORDS: {script['thumbnail_idea']['words']}\n"
            f"SCHEDULED PUBLISH: {publish_label}\n\n"
            f"DESCRIPTION:\n{description}\n",
            encoding="utf-8",
        )

        if not test_offline:
            history["used_topics"].append(script["chosen_topic"])
            history["used_titles"].append(script["video_title"])
            history["used_urls"] = list(used_urls)
            _save_history(history_path, history)

        if skip_upload or test_offline:
            log(f"Skipping YouTube upload (--skip-upload / --test-offline). Planned publish: {publish_label}")
            return {
                "status": "rendered",
                "topic": script["chosen_topic"],
                "video": str(final_mp4),
                "planned_publish_at": publish_at_utc,
                "sync": sync_check,
            }

        token = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
        if not token:
            raise RuntimeError(
                "YOUTUBE_TOKEN_JSON is missing in GitHub Secrets. Add it or run with skip_upload=true."
            )
        log(f"Uploading '{script['video_title']}' to YouTube -> scheduled for {publish_label}...")
        upload = upload_to_youtube(
            final_mp4,
            script["video_title"],
            description,
            script["hashtags"],
            token,
            notify_subscribers=notify_subscribers,
            publish_at_utc=publish_at_utc,
        )
        log(f"Uploaded cleanly: {upload}")
        return {"status": "uploaded", "upload": upload, "sync": sync_check}


def main() -> None:
    parser = argparse.ArgumentParser(description="Direct YouTube automation pipeline (no Modal required).")
    parser.add_argument("--format", choices=("short", "long"), default="short")
    parser.add_argument("--topic", default="")
    parser.add_argument("--bgm", default="auto", help="Shorts background music: auto, 1, 2, 3, 4, or file path")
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
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
