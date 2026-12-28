#!/usr/bin/env python3
"""Direct YouTube Automation Pipeline (No Modal required).

Runs cleanly on GitHub Actions (free Ubuntu runner), Google Colab, or locally.

Includes:
  - Strict Long-Form & Short-Form scripting rules (single topic lock, child-simple
    clarity, zero fluff, curiosity gap open loops, [VISUAL / B-ROLL] every 3-5s,
    [ON-SCREEN TEXT] highlights, [SFX / MUSIC] cues, looping Shorts ending,
    Long-Form Thumbnail Idea, comment question, 3-5 hashtags).
  - Resilient never-stopping voiceover via `voiceover_guard.py`:
      Edge-TTS multi-voice retries -> truncation check vs word count ->
      sentence-by-sentence split recovery -> independent gTTS fallback ->
      captions clamped strictly to verified audio duration -> final A/V sync gate.
  - Videos-first media & SFX via `open_media_fetcher.py`:
      NASA video -> Wikimedia video -> Pixabay video -> NASA image ->
      Wikimedia image -> Pixabay image/3D illustration -> optional Pexels video ->
      clean animated backdrop fallback.
      SFX: Wikimedia audio -> NASA audio -> optional Freesound -> FFmpeg synth WAV.
  - Private YouTube Data API v3 upload using `YOUTUBE_TOKEN_JSON`.

Usage:
    python pipelines/auto_youtube.py --format short --skip-upload
    python pipelines/auto_youtube.py --format long --topic "How Jet Engines Work"
    python pipelines/auto_youtube.py --format short --dry-run
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SCRIPT_DIR = Path(__file__).resolve().parent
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
    "How a Saturn V rocket actually lifts 6 million pounds off Earth",
    "Why airplane windows are round instead of square",
    "How submarines sink and float using nothing but air and water",
    "Why lightning strikes the tallest buildings first",
    "How bridges hold thousands of tons without collapsing",
)

DEFAULT_TOPICS_LONG = (
    "How Apollo 11 Landed on the Moon With Less Memory Than a Smartwatch",
    "How One Tiny Software Bug Cost $440 Million in 45 Minutes",
    "How a Jet Engine Compresses Air at 30,000 Feet",
    "Why Ships Made of Heavy Steel Never Sink",
    "How GPS Satellites Know Your Exact Spot on Earth",
)

DEFAULT_VOICE = "en-US-AndrewMultilingualNeural"
SHORT_VOICE = "en-US-ChristopherNeural"
FPS = 30
XFADE_COMP_SEC = 0.0  # concat pipeline keeps exact scene-locked audio duration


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


def generate_script_with_gemini(
    topic: str,
    video_format: str,
    api_key: str,
) -> dict[str, Any]:
    """Generate a strict-format Short or Long-Form script using Gemini."""
    from google import genai
    from google.genai import types

    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing. Add it in GitHub Settings -> Secrets and variables -> Actions.")

    client = genai.Client(api_key=api_key)
    is_short = video_format == "short"

    if is_short:
        structure_rules = (
            "- Format: YouTube Short (9:16 vertical, 45-60 seconds total).\n"
            "- Chapters: EXACTLY 1 chapter containing 8 to 10 fast scenes (3-5 seconds each).\n"
            "- Hook: Punchy 3-second opening line stating the topic + strongest visual immediately.\n"
            "- Ending: Final spoken line MUST loop smoothly back into the opening hook sentence, plus a 1-sentence takeaway and 1 easy comment question.\n"
            "- Total spoken words: roughly 110 to 150 words."
        )
    else:
        structure_rules = (
            "- Format: Long-Form YouTube video (16:9 horizontal, 3-5 minutes total).\n"
            "- Chapters: 5 clear chapters, 4 scenes per chapter (20 fast, focused scenes total).\n"
            "- Thumbnail Idea: simple high-contrast visual concept + 2-3 bold words.\n"
            "- Hook: Punchy 5-second opening line delivering the title's promise + strongest visual.\n"
            "- Ending: 1-sentence main takeaway + 1 easy comment question.\n"
            "- Total spoken words: roughly 420 to 650 words across all 20 scenes."
        )

    prompt = f"""Write ONE YouTube script strictly about this single topic: "{topic}"

CORE RULES (follow EVERY rule strictly):
1. Lock onto the single chosen topic from the first word to the last — never drift, ramble, or repeat yourself.
2. Explain every idea so simply and clearly that even a child can understand it, while still giving real value.
3. Every sentence must add new information directly tied to the topic; delete all fluff, filler, and vague intros.
4. Use the Curiosity Gap (Open Loops): tease a payoff early (e.g., "The third step is the most surprising" or "And the reason why happens at the very end").
5. Keep the pace fast: pair EVERY spoken line with a specific visual_cue (concrete searchable film/photo subject for NASA/Wikimedia/Pixabay), crisp 2-5 word on_screen_text, and subtle sfx_music_cue.

STRUCTURE:
{structure_rules}

Return ONLY valid JSON matching this exact structure (no markdown fences, no commentary):
{{
  "chosen_topic": "{topic}",
  "video_title": "Short clickable title under 65 chars with main keyword",
  "thumbnail_idea": {{"visual": "High-contrast visual concept", "words": "2-3 BOLD WORDS"}},
  "hook": "Opening punchy hook sentence with strongest visual",
  "ending_takeaway": "1-sentence main takeaway",
  "comment_question": "1 simple question to spark comments",
  "hashtags": ["#TopicTag1", "#TopicTag2", "#TopicTag3"],
  "chapters": [
    {{
      "chapter_title": "Short Chapter Title",
      "scenes": [
        {{
          "narration": "Direct, simple spoken sentence (12-28 words).",
          "visual_cue": "Exact searchable subject (e.g., Apollo 11 Saturn V launch flames)",
          "on_screen_text": "2-5 WORD HIGHLIGHT",
          "sfx_music_cue": "whoosh or rumble or chime or tick"
        }}
      ]
    }}
  ]
}}"""

    models = ("gemini-2.5-flash", "gemini-2.0-flash")
    last_err = ""
    for model_name in models:
        for attempt in range(1, 3):
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.7,
                    ),
                )
                data = _parse_json_object(resp.text or "")
                chapters = data.get("chapters") or []
                if not chapters or not any(ch.get("scenes") for ch in chapters):
                    raise ValueError("Gemini returned zero scenes.")
                return _normalize_script(data, topic, video_format)
            except Exception as exc:
                last_err = f"{model_name} attempt {attempt}: {str(exc)[:180]}"
                log(f"  [script] retry after error: {last_err}")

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

    return {
        "format": video_format,
        "chosen_topic": str(data.get("chosen_topic") or topic).strip(),
        "video_title": raw_title,
        "thumbnail_idea": thumb,
        "hook": str(data.get("hook") or chapters_out[0]["scenes"][0]["narration"]).strip(),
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


def _search_pexels_video_fallback(query: str, out_dir: Path, api_key: str, used: set[str]) -> dict[str, Any] | None:
    """Optional Pexels video fallback only when NASA, Wikimedia, and Pixabay all return empty."""
    key = (api_key or "").strip()
    if not key or not query:
        return None
    try:
        url = f"https://api.pexels.com/videos/search?{urlencode({'query': query, 'per_page': 4})}"
        req = Request(url, headers={"Authorization": key, "User-Agent": "DocuStreamStudio/1.0"})
        with urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        for vid in payload.get("videos") or []:
            files = [f for f in (vid.get("video_files") or []) if f.get("file_type") == "video/mp4" and f.get("link")]
            files.sort(key=lambda f: abs(int(f.get("width") or 0) - 1280))
            if not files:
                continue
            link = str(files[0]["link"])
            if link in used or not link.startswith("https://"):
                continue
            dest = out_dir / f"pexels_video_{vid.get('id')}.mp4"
            dl_req = Request(link, headers={"User-Agent": "DocuStreamStudio/1.0"})
            with urlopen(dl_req, timeout=30) as dl:
                dest.write_bytes(dl.read(60 * 1024 * 1024))
            if dest.is_file() and dest.stat().st_size > 10_000:
                used.add(link)
                return {"path": str(dest), "media_type": "video", "source": "pexels", "url": link}
    except Exception:
        return None
    return None


def _generate_fallback_backdrop(out_png: Path, width: int, height: int, scene_index: int) -> dict[str, Any]:
    """Generate a clean dark slate visual backdrop via FFmpeg if every online media source is unreachable."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    colors = ("0x0f172a", "0x111827", "0x172554", "0x1e1b4b")
    bg = colors[scene_index % len(colors)]
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={bg}:s={width}x{height}:d=1",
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

    # Very subtle dark low ambient pulse bed (never overpowers voiceover)
    ambient_src = "sine=frequency=65:duration={:.3f},volume=0.025".format(safe_dur)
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


def upload_to_youtube(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    token_json_str: str,
    notify_subscribers: bool = False,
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
    body = {
        "snippet": {
            "title": title[:95],
            "description": description[:4900],
            "tags": [t.lstrip("#") for t in tags[:10]],
            "categoryId": "27",
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False,
        },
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
    return {"id": resp.get("id"), "url": f"https://youtu.be/{resp.get('id')}", "privacyStatus": "private"}


def run_pipeline(
    video_format: str,
    topic: str,
    out_dir: Path,
    dry_run: bool,
    skip_upload: bool,
    notify_subscribers: bool,
    test_offline: bool,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    is_short = video_format == "short"
    width, height = (1080, 1920) if is_short else (1920, 1080)
    voice = SHORT_VOICE if is_short else DEFAULT_VOICE

    if not topic:
        pool = DEFAULT_TOPICS_SHORT if is_short else DEFAULT_TOPICS_LONG
        topic = pool[datetime.now(timezone.utc).timetuple().tm_yday % len(pool)]

    log(f"Starting {video_format.upper()} pipeline | topic='{topic}' | size={width}x{height}")

    if test_offline:
        script = _build_offline_test_script(topic, video_format)
    else:
        script = generate_script_with_gemini(topic, video_format, os.getenv("GEMINI_API_KEY", "").strip())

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
        used_urls: set[str] = set()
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
                    # Synthetic clean audible tone for offline FFmpeg verification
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
                            rate="-6%" if is_short else "+0%",
                            pitch="-3Hz" if is_short else "+0Hz",
                            log_fn=log,
                        )
                    )

                log(f"  Scene {scene_idx}/{total_scenes}: audio={dur:.2f}s ({engine})")

                media: dict[str, Any] | None = None
                if not test_offline:
                    media = fetch_best_visual_media(
                        [sc["visual_cue"], script["chosen_topic"]],
                        media_dir,
                        used_urls=used_urls,
                        pixabay_api_key=pixabay_key,
                    )
                    if not media and pexels_key:
                        media = _search_pexels_video_fallback(sc["visual_cue"], media_dir, pexels_key, used_urls)
                if not media:
                    media = _generate_fallback_backdrop(media_dir / f"bg_{scene_idx:03d}.png", width, height, scene_idx)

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

        if not is_short:
            _create_thumbnail(out_dir / "thumbnail.png", script["thumbnail_idea"]["words"], final_mp4)

        description = _build_description(script, chapter_times)
        (out_dir / "metadata.txt").write_text(
            f"TITLE: {script['video_title']}\n\nDESCRIPTION:\n{description}\n",
            encoding="utf-8",
        )

        if skip_upload or test_offline:
            log("Skipping YouTube upload (--skip-upload / --test-offline).")
            return {"status": "rendered", "video": str(final_mp4), "sync": sync_check}

        token = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
        if not token:
            raise RuntimeError(
                "YOUTUBE_TOKEN_JSON is missing in GitHub Secrets. Add it or run with skip_upload=true."
            )
        log(f"Uploading '{script['video_title']}' to YouTube (privacyStatus='private')...")
        upload = upload_to_youtube(
            final_mp4,
            script["video_title"],
            description,
            script["hashtags"],
            token,
            notify_subscribers=notify_subscribers,
        )
        log(f"Uploaded cleanly: {upload}")
        return {"status": "uploaded", "upload": upload, "sync": sync_check}


def main() -> None:
    parser = argparse.ArgumentParser(description="Direct YouTube automation pipeline (no Modal required).")
    parser.add_argument("--format", choices=("short", "long"), default="short")
    parser.add_argument("--topic", default="")
    parser.add_argument("--out", default="output")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-upload", action="store_true")
    parser.add_argument("--notify-subscribers", default="false")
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
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
