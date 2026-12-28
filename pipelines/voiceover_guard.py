#!/usr/bin/env python3
"""Resilient Voiceover Guard — prevents voiceover dropouts in long-form & Shorts videos.

Root causes fixed:
1. Edge-TTS WebSocket drops returning empty or silently truncated MP3 files while
   captions keep displaying for the full narration text.
2. No automatic fallback engine when Edge-TTS throttles on 25-30 scene long-form scripts.
3. Silent/corrupt audio segments passing into FFmpeg `acrossfade` / `amix` chains.
4. Captions extending past the actual verified spoken audio duration.

Drop-in usage inside `pipeline/render_video.py` (long-form) or Modal pipelines:
    from pipelines.voiceover_guard import (
        synthesize_reliable_voiceover,
        clamp_cues_to_audio_duration,
        verify_audio_matches_video,
    )
"""
from __future__ import annotations

import asyncio
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

DEFAULT_VOICE_FALLBACKS: tuple[str, ...] = (
    "en-US-AndrewMultilingualNeural",
    "en-US-AndrewNeural",
    "en-US-BrianNeural",
    "en-US-ChristopherNeural",
    "en-GB-RyanNeural",
)


def count_spoken_words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z0-9]+)?", text or ""))


def estimate_min_speech_duration(text: str) -> float:
    """Lower-bound speech duration (seconds) to catch silently truncated TTS outputs.

    Even fast English narration (~4.0 words/sec) never finishes 30 words in 2 seconds.
    """
    words = count_spoken_words(text)
    if words == 0:
        return 0.0
    if words <= 3:
        return 0.45
    return round(max(0.6, words / 4.2), 2)


def split_into_sentences(text: str, max_words_per_chunk: int = 24) -> list[str]:
    """Split long narration into short sentence chunks so TTS WebSockets never stall or truncate."""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return []
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", clean) if p.strip()]
    chunks: list[str] = []
    for part in parts:
        words = part.split()
        if len(words) <= max_words_per_chunk:
            chunks.append(part)
        else:
            for i in range(0, len(words), max_words_per_chunk):
                chunks.append(" ".join(words[i : i + max_words_per_chunk]))
    return chunks


def probe_stream_duration(path: Path, stream_selector: str = "") -> float:
    """Probe container or specific stream ('v:0' / 'a:0') duration safely in seconds."""
    cmd = ["ffprobe", "-v", "error"]
    if stream_selector:
        cmd.extend(["-select_streams", stream_selector, "-show_entries", "stream=duration"])
    else:
        cmd.extend(["-show_entries", "format=duration"])
    cmd.extend(["-of", "default=noprint_wrappers=1:nokey=1", str(path)])
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        return 0.0
    raw = proc.stdout.strip().splitlines()
    for line in raw:
        try:
            val = float(line.strip())
            if val > 0:
                return val
        except ValueError:
            continue
    if stream_selector:
        return probe_stream_duration(path, "")
    return 0.0


def is_audio_audible(path: Path, min_max_db: float = -48.0) -> bool:
    """Confirm the audio file contains real speech energy rather than dead silence."""
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    match = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", proc.stderr or "")
    if not match:
        return False
    return float(match.group(1)) > min_max_db


def is_voiceover_valid(path: Path, text: str) -> tuple[bool, float, str]:
    """Check that synthesized voiceover is non-empty, audible, and not truncated."""
    if not path.is_file() or path.stat().st_size < 1024:
        return False, 0.0, "missing_or_too_small"
    dur = probe_stream_duration(path, "a:0")
    min_dur = estimate_min_speech_duration(text)
    if dur <= 0.3:
        return False, dur, f"invalid_duration({dur:.2f}s)"
    if min_dur > 0 and dur < min_dur:
        return False, dur, f"truncated({dur:.2f}s<{min_dur:.2f}s)"
    if not is_audio_audible(path):
        return False, dur, "silent_audio"
    return True, dur, "ok"


def clamp_cues_to_audio_duration(
    cues: list[tuple[float, float, str]],
    audio_duration_sec: float,
) -> list[tuple[float, float, str]]:
    """Ensure caption cues never continue displaying past the verified spoken audio duration."""
    safe_dur = max(0.0, float(audio_duration_sec))
    clamped: list[tuple[float, float, str]] = []
    for start, end, txt in cues:
        clean = re.sub(r"\s+", " ", str(txt or "")).strip()
        if not clean:
            continue
        s = max(0.0, float(start))
        e = min(safe_dur, float(end))
        if s < safe_dur and e > s + 0.04:
            clamped.append((s, e, clean))
    return clamped


def _build_even_cues(text: str, duration_sec: float, chunk_size: int = 4) -> list[tuple[float, float, str]]:
    words = text.split()
    if not words:
        return []
    groups = [" ".join(words[i : i + chunk_size]) for i in range(0, len(words), chunk_size)]
    step = duration_sec / len(groups)
    return [(round(i * step, 3), round((i + 1) * step, 3), g) for i, g in enumerate(groups)]


def _concat_mp3_parts(part_paths: list[Path], out_mp3: Path) -> None:
    if len(part_paths) == 1:
        out_mp3.write_bytes(part_paths[0].read_bytes())
        return
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
        list_path = Path(fh.name)
        for p in part_paths:
            escaped = str(p.resolve()).replace("'", "'\\''")
            fh.write(f"file '{escaped}'\n")
    try:
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(list_path),
                "-ar", "48000", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "192k",
                str(out_mp3),
            ],
            check=True,
        )
    finally:
        list_path.unlink(missing_ok=True)


async def _synth_once_edge(
    text: str,
    voice: str,
    out_mp3: Path,
    rate: str,
    pitch: str,
    timeout_sec: float,
) -> list[tuple[float, float, str]]:
    import edge_tts

    comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
    audio_chunks: list[bytes] = []
    word_events: list[tuple[float, float, str]] = []

    async def _collect() -> None:
        async for chunk in comm.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                audio_chunks.append(chunk["data"])
            elif ctype == "WordBoundary":
                st = float(chunk.get("offset", 0)) / 10_000_000.0
                dr = max(0.08, float(chunk.get("duration", 0)) / 10_000_000.0)
                w = str(chunk.get("text") or "").strip()
                if w:
                    word_events.append((st, st + dr, w))

    await asyncio.wait_for(_collect(), timeout=timeout_sec)
    if not audio_chunks:
        raise RuntimeError(f"edge-tts returned zero audio bytes for voice={voice}")
    out_mp3.write_bytes(b"".join(audio_chunks))

    cues: list[tuple[float, float, str]] = []
    for i in range(0, len(word_events), 4):
        grp = word_events[i : i + 4]
        s = grp[0][0]
        e = max(s + 0.25, grp[-1][1])
        cues.append((s, e, " ".join(g[2] for g in grp)))
    return cues


def _synth_gtts(text: str, out_mp3: Path) -> None:
    from gtts import gTTS

    tts = gTTS(text=text, lang="en", slow=False)
    tts.save(str(out_mp3))


async def synthesize_reliable_voiceover(
    text: str,
    out_mp3: Path,
    preferred_voice: str = "en-US-AndrewMultilingualNeural",
    rate: str = "+0%",
    pitch: str = "+0Hz",
    max_attempts_per_voice: int = 3,
    timeout_sec: float = 90.0,
    log_fn: Callable[[str], None] | None = None,
    _allow_split: bool = True,
) -> tuple[list[tuple[float, float, str]], float, str]:
    """Synthesize verified, non-truncated narration MP3 with multi-voice retry, gTTS fallback, and sentence splitting.

    Returns: `(clamped_caption_cues, verified_audio_duration_sec, engine_used)`.
    Raises `RuntimeError` only if every Edge-TTS voice, sentence split, and gTTS fallback fails.
    """
    clean_text = re.sub(r"\s+", " ", (text or "").strip())
    if not clean_text:
        raise ValueError("Cannot synthesize empty narration text.")

    ordered_voices = list(dict.fromkeys([preferred_voice, *DEFAULT_VOICE_FALLBACKS]))
    last_reason = "unknown"

    def _log(msg: str) -> None:
        if log_fn:
            log_fn(msg)

    # Tier 1 & 2: Preferred voice + fallback voice chain with retries & truncation checks
    for voice in ordered_voices:
        for attempt in range(1, max_attempts_per_voice + 1):
            try:
                raw_cues = await _synth_once_edge(clean_text, voice, out_mp3, rate, pitch, timeout_sec)
                ok, dur, reason = is_voiceover_valid(out_mp3, clean_text)
                if ok:
                    cues = clamp_cues_to_audio_duration(raw_cues, dur) if raw_cues else _build_even_cues(clean_text, dur)
                    return cues, dur, f"edge-tts:{voice}"
                last_reason = f"{voice} attempt {attempt}: {reason}"
                _log(f"[voiceover_guard] Rejected {last_reason}; retrying...")
            except Exception as exc:
                last_reason = f"{voice} attempt {attempt}: {str(exc)[:120]}"
                _log(f"[voiceover_guard] TTS error ({last_reason}); retrying...")
            await asyncio.sleep(min(6.0, 1.2 * (2 ** (attempt - 1))))

    # Tier 3: Sentence-by-sentence split recovery for long lines that drop mid-stream
    if _allow_split:
        sentences = split_into_sentences(clean_text, max_words_per_chunk=22)
        if len(sentences) > 1:
            _log(f"[voiceover_guard] Falling back to sentence-by-sentence synthesis ({len(sentences)} chunks)...")
            with tempfile.TemporaryDirectory(prefix="vo_split_") as tmp_dir:
                part_paths: list[Path] = []
                combined_cues: list[tuple[float, float, str]] = []
                offset = 0.0
                split_ok = True
                for idx, sentence in enumerate(sentences, start=1):
                    part_mp3 = Path(tmp_dir) / f"part_{idx:02d}.mp3"
                    try:
                        p_cues, p_dur, _ = await synthesize_reliable_voiceover(
                            sentence,
                            part_mp3,
                            preferred_voice=preferred_voice,
                            rate=rate,
                            pitch=pitch,
                            max_attempts_per_voice=2,
                            timeout_sec=timeout_sec,
                            log_fn=log_fn,
                            _allow_split=False,
                        )
                        part_paths.append(part_mp3)
                        for s, e, txt in p_cues:
                            combined_cues.append((offset + s, offset + e, txt))
                        offset += p_dur
                    except Exception as exc:
                        last_reason = f"split_chunk_{idx}: {str(exc)[:120]}"
                        split_ok = False
                        break
                if split_ok and part_paths:
                    _concat_mp3_parts(part_paths, out_mp3)
                    ok, dur, reason = is_voiceover_valid(out_mp3, clean_text)
                    if ok:
                        return clamp_cues_to_audio_duration(combined_cues, dur), dur, "edge-tts:split_recovery"
                    last_reason = f"split_concat: {reason}"

    # Tier 4: Independent gTTS fallback (immune to Edge-TTS WebSocket drops/throttling)
    try:
        _log("[voiceover_guard] Using gTTS fallback engine...")
        await asyncio.to_thread(_synth_gtts, clean_text, out_mp3)
        ok, dur, reason = is_voiceover_valid(out_mp3, clean_text)
        if ok:
            return _build_even_cues(clean_text, dur), dur, "gtts"
        last_reason = f"gtts: {reason}"
    except Exception as exc:
        last_reason = f"gtts_error: {str(exc)[:120]}"

    raise RuntimeError(f"All voiceover engines failed for text ({clean_text[:60]!r}): {last_reason}")


def verify_audio_matches_video(mp4_path: Path, max_drift_sec: float = 0.5) -> dict[str, float | bool]:
    """Fail-safe final check ensuring rendered MP4 audio stream spans the entire video."""
    v_dur = probe_stream_duration(mp4_path, "v:0")
    a_dur = probe_stream_duration(mp4_path, "a:0")
    drift = round(v_dur - a_dur, 3)
    return {
        "ok": a_dur > 0 and drift <= max_drift_sec,
        "video_duration_sec": round(v_dur, 3),
        "audio_duration_sec": round(a_dur, 3),
        "audio_shortfall_sec": drift,
    }
