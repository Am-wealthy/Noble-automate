#!/usr/bin/env python3
"""Studio Voiceover Engine — Kokoro ONNX (CPU-friendly, free, warm & human).

Replaces edge-tts with local Kokoro ONNX (`kokoro-onnx` + `soundfile`) so every
narration sounds warm, natural, and documentary-grade with zero robotic WebSocket
dropouts and zero silent fallbacks to flat voices.

Key stages:
  1. Lazy-loaded Kokoro ONNX model (`models/kokoro/kokoro-v1.0.onnx` + `voices-v1.0.bin`).
  2. Synthesizes full beats/chapters in one pass so intonation flows naturally across sentences.
  3. Automatically trims leading & trailing dead-air silence using FFmpeg `silenceremove`.
  4. Stitches beats with tight, intentional pauses (150–250 ms normal, 300–400 ms before major reveals).
  5. Applies a studio vocal mastering chain (warmth EQ, presence EQ, compression, loudnorm).
  6. Keeps `edge-tts` completely out of the primary path.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
KOKORO_MODEL_DIR = Path(os.getenv("KOKORO_MODEL_DIR", str(REPO_ROOT / "models" / "kokoro")))
KOKORO_MODEL_FILE = KOKORO_MODEL_DIR / "kokoro-v1.0.onnx"
KOKORO_VOICES_FILE = KOKORO_MODEL_DIR / "voices-v1.0.bin"
KOKORO_MODEL_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx"
KOKORO_VOICES_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin"

# Natural documentary voices (am_michael US male, bm_george UK male, af_heart US female)
DEFAULT_KOKORO_VOICE = "am_michael"
RECOMMENDED_VOICES: tuple[str, ...] = ("am_michael", "bm_george", "af_heart")
DEFAULT_KOKORO_SPEED = 1.03  # natural sweet spot: 1.02 - 1.05

NORMAL_PAUSE_MS = 200   # 150-250 ms for normal beat transitions
REVEAL_PAUSE_MS = 350   # 300-400 ms only before a major reveal

# Exact requested silence trim filter (leading + trailing dead-air removal)
SILENCE_TRIM_FILTER = (
    "silenceremove=start_periods=1:start_duration=0.05:start_threshold=-40dB,"
    "areverse,"
    "silenceremove=start_periods=1:start_duration=0.05:start_threshold=-40dB,"
    "areverse"
)

# Exact requested studio vocal mastering chain applied before muxing into final video
STUDIO_VOCAL_CHAIN = (
    "highpass=f=80,"
    "equalizer=f=220:t=q:w=1:g=2,"
    "equalizer=f=3500:t=q:w=1:g=2,"
    "acompressor=threshold=-18dB:ratio=3:attack=5:release=50,"
    "loudnorm=I=-16:TP=-1.5:LRA=11"
)

_KOKORO_INSTANCE: Any = None


def count_spoken_words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z0-9]+)?", text or ""))


def estimate_min_speech_duration(text: str) -> float:
    """Lower-bound speech duration (seconds) to catch silently truncated TTS outputs."""
    words = count_spoken_words(text)
    if words == 0:
        return 0.0
    if words <= 3:
        return 0.40
    return round(max(0.55, words / 4.4), 2)


def clamp_pause_ms(pause_ms: int | float, is_major_reveal: bool = False) -> int:
    """Keep inter-beat pauses tightly controlled (150-250 ms normal, 300-400 ms before major reveals)."""
    if is_major_reveal:
        val = int(round(pause_ms)) if pause_ms else REVEAL_PAUSE_MS
        return max(300, min(400, val))
    val = int(round(pause_ms)) if pause_ms else NORMAL_PAUSE_MS
    return max(150, min(250, val))


def probe_stream_duration(path: Path, stream_selector: str = "") -> float:
    """Probe container or specific stream ('v:0' / 'a:0') duration safely in seconds."""
    cmd = ["ffprobe", "-v", "error"]
    if stream_selector:
        cmd.extend(["-select_streams", stream_selector, "-show_entries", "stream=duration"])
    else:
        cmd.extend(["-show_entries", "format=duration"])
    cmd.extend(["-of", "default=noprint_wrappers=1:nokey=1", str(path)])
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        return 0.0
    for line in proc.stdout.strip().splitlines():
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
        timeout=20,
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
    if dur <= 0.25:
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


def build_weighted_caption_cues(
    caption_text: str,
    duration_sec: float,
    words_per_cue: int = 5,
    offset_sec: float = 0.0,
) -> list[tuple[float, float, str]]:
    """Build natural timing cues weighted by word length & punctuation pauses across a beat."""
    clean = re.sub(r"\s+", " ", (caption_text or "").strip())
    words = clean.split()
    if not words or duration_sec <= 0:
        return []

    def _weight(w: str) -> float:
        base = max(1.0, len(re.sub(r"[^A-Za-z0-9]", "", w)) * 0.22 + 0.65)
        if w.endswith((".", "!", "?")):
            base += 0.9
        elif w.endswith(("—", "...", "…")):
            base += 0.7
        elif w.endswith((",", ";", ":")):
            base += 0.35
        return base

    groups = [" ".join(words[i : i + words_per_cue]) for i in range(0, len(words), words_per_cue)]
    weights = [sum(_weight(w) for w in g.split()) for g in groups]
    total_w = sum(weights) or 1.0

    cues: list[tuple[float, float, str]] = []
    cursor = offset_sec
    for grp, wt in zip(groups, weights):
        seg_dur = duration_sec * (wt / total_w)
        end = min(offset_sec + duration_sec, cursor + seg_dur)
        if end > cursor + 0.04:
            cues.append((round(cursor, 3), round(end, 3), grp))
        cursor = end
    return cues


def normalize_voice_and_speed(voice: str | None = None, speed: float | None = None) -> tuple[str, float]:
    """Validate Kokoro voice name and clamp default documentary speed to the 1.02-1.05 sweet spot."""
    chosen_voice = (voice or os.getenv("KOKORO_VOICE", "") or DEFAULT_KOKORO_VOICE).strip()
    if not chosen_voice:
        chosen_voice = DEFAULT_KOKORO_VOICE
    raw_speed = speed
    if raw_speed is None:
        env_spd = os.getenv("KOKORO_SPEED", "").strip()
        try:
            raw_speed = float(env_spd) if env_spd else DEFAULT_KOKORO_SPEED
        except ValueError:
            raw_speed = DEFAULT_KOKORO_SPEED
    clamped_speed = round(max(0.85, min(1.25, float(raw_speed))), 2)
    return chosen_voice, clamped_speed


def _load_kokoro(model_path: Path | None = None, voices_path: Path | None = None) -> Any:
    """Lazy-load and cache a single Kokoro ONNX instance per process."""
    global _KOKORO_INSTANCE
    if _KOKORO_INSTANCE is not None:
        return _KOKORO_INSTANCE

    m_path = Path(model_path or KOKORO_MODEL_FILE)
    v_path = Path(voices_path or KOKORO_VOICES_FILE)
    if not m_path.is_file() or not v_path.is_file():
        raise FileNotFoundError(
            f"Kokoro ONNX model files missing (expected {m_path} and {v_path}). "
            f"Download them from {KOKORO_MODEL_URL} and {KOKORO_VOICES_URL}."
        )
    try:
        from kokoro_onnx import Kokoro
    except ImportError as exc:
        raise RuntimeError("kokoro-onnx is not installed. Run: pip install kokoro-onnx soundfile") from exc

    _KOKORO_INSTANCE = Kokoro(str(m_path), str(v_path))
    return _KOKORO_INSTANCE


def _voice_lang_for(voice: str) -> str:
    """Pick the matching Kokoro phonemizer language code from the voice prefix."""
    prefix = (voice or "").strip().lower()[:2]
    if prefix in ("bm", "bf"):
        return "en-gb"
    return "en-us"


_REAL_SPELLED_ACRONYMS = {
    "AI", "AM", "ATM", "BBC", "CEO", "CIA", "CNN", "CPU", "DNA", "EU", "FBI",
    "FM", "GPS", "GPU", "HBO", "HD", "HTML", "HTTP", "ICU", "ID", "IO", "IP",
    "IRS", "IT", "JSON", "LED", "LCD", "MIT", "MRI", "MVP", "NBA", "NFL", "NHL",
    "NYC", "PDF", "PHD", "PM", "PR", "RAM", "RGB", "RNA", "RPM", "SMS", "SQL",
    "SUV", "TV", "UAE", "UFO", "UK", "UN", "UPS", "URL", "US", "USA", "USB",
    "UV", "VIP", "VR", "WIFI", "WWE",
}


def _de_spell_token(word: str) -> str:
    """Prevent Kokoro's G2P from spelling ALL-CAPS words or hyphenated stress chunks letter-by-letter."""
    # Hyphenated phonetic chunks like `lah-lee-BEH-lah`, `ahl-KAHZ-neh`, `VAR-dzee-uh`, `buh-SAWLT`
    if "-" in word and any(part.isupper() and len(part) >= 2 for part in word.split("-")):
        parts = [p.lower() for p in word.split("-") if p]
        return " ".join(parts)
    # Strip trailing/leading punctuation to inspect core token
    m = re.match(r"^([^A-Za-z]*)([A-Za-z]+)([^A-Za-z]*)$", word)
    if not m:
        return word
    lead, core, trail = m.groups()
    if core.isupper() and len(core) >= 2 and core not in _REAL_SPELLED_ACRONYMS:
        # Normal English ALL-CAPS word (e.g., PETRA, ROCK, TOP, SAWLT) -> Title/lowercase so Kokoro speaks it!
        return f"{lead}{core.capitalize() if len(core) >= 4 else core.lower()}{trail}"
    return word


def _prepare_text_for_kokoro(tts_text: str) -> str:
    """Normalize punctuation and strip letter-spelling triggers so Kokoro sounds smooth and never spells words."""
    t = str(tts_text or "").strip()
    t = t.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    t = t.replace("`", "'").replace("*", " ").replace("_", " ").replace("[", " ").replace("]", " ")
    t = re.sub(r"#(\d+)\b", r"number \1", t)
    t = t.replace("—", ", ").replace("–", ", ").replace("--", ", ").replace("…", ". ")
    t = t.replace("...", ". ")
    t = re.sub(r"\s+", " ", t).strip()
    # Prevent letter-by-letter spelling of ALL-CAPS words and hyphenated uppercase syllable tokens
    t = " ".join(_de_spell_token(tok) for tok in t.split(" "))
    # Clean duplicate/awkward punctuation before sending to Kokoro
    t = re.sub(r"\s*,\s*,+", ", ", t)
    t = re.sub(r",\s*([.?!])", r"\1", t)
    t = re.sub(r"\s+([,.;:?!])", r"\1", t)
    t = re.sub(r"([.?!]){2,}", r"\1", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def trim_silence_ffmpeg(in_audio: Path, out_wav: Path, timeout_sec: int = 45) -> Path:
    """Trim leading and trailing dead-air silence and apply tiny click-free micro fades."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    raw_trimmed = out_wav.with_name(f".{out_wav.stem}_rawtrim.wav")
    try:
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(in_audio),
                "-af", SILENCE_TRIM_FILTER,
                "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le",
                str(raw_trimmed),
            ],
            check=True,
            timeout=timeout_sec,
        )
        dur = probe_stream_duration(raw_trimmed, "a:0")
        if dur >= 0.12:
            fade_out_st = max(0.02, round(dur - 0.032, 3))
            af = f"afade=t=in:st=0:d=0.015,afade=t=out:st={fade_out_st:.3f}:d=0.030"
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(raw_trimmed),
                    "-af", af,
                    "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le",
                    str(out_wav),
                ],
                check=True,
                timeout=timeout_sec,
            )
        else:
            raw_trimmed.replace(out_wav)
    finally:
        raw_trimmed.unlink(missing_ok=True)
    return out_wav


def apply_studio_vocal_chain(in_audio: Path, out_audio: Path, timeout_sec: int = 120) -> Path:
    """Apply the exact studio vocal mastering chain before muxing into the final video."""
    out_audio.parent.mkdir(parents=True, exist_ok=True)
    ext = out_audio.suffix.lower()
    codec_args = ["-c:a", "libmp3lame", "-b:a", "192k"] if ext == ".mp3" else ["-c:a", "pcm_s16le"]
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(in_audio),
        "-af", STUDIO_VOCAL_CHAIN,
        "-ar", "48000", "-ac", "2",
        *codec_args,
        str(out_audio),
    ]
    subprocess.run(cmd, check=True, timeout=timeout_sec)
    return out_audio


def concat_beats_with_pauses(
    beat_audio_and_pauses: list[tuple[Path, int]],
    out_wav: Path,
    sample_rate: int = 48000,
    timeout_sec: int = 120,
) -> tuple[list[tuple[float, float]], float]:
    """Concatenate trimmed beat WAVs inserting tight controlled silence pauses between beats.

    `beat_audio_and_pauses`: list of `(trimmed_wav_path, pause_after_ms)`.
    Returns `(beat_time_ranges, total_duration_sec)`.
    """
    if not beat_audio_and_pauses:
        raise ValueError("No beat audio files provided to concatenate.")

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    ranges: list[tuple[float, float]] = []
    cursor = 0.0

    with tempfile.TemporaryDirectory(prefix="vo_stitch_") as tmp_dir:
        tmp = Path(tmp_dir)
        list_path = tmp / "concat.txt"
        entries: list[Path] = []
        last_idx = len(beat_audio_and_pauses) - 1

        for idx, (wav_path, pause_ms) in enumerate(beat_audio_and_pauses):
            dur = probe_stream_duration(wav_path, "a:0")
            ranges.append((round(cursor, 3), round(cursor + dur, 3)))
            entries.append(wav_path)
            cursor += dur

            if idx < last_idx and pause_ms > 0:
                pause_sec = pause_ms / 1000.0
                pad_wav = tmp / f"pause_{idx:03d}_{pause_ms}ms.wav"
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", f"anullsrc=r={sample_rate}:cl=mono:d={pause_sec:.3f}",
                        "-ar", str(sample_rate), "-ac", "1", "-c:a", "pcm_s16le",
                        str(pad_wav),
                    ],
                    check=True,
                    timeout=15,
                )
                entries.append(pad_wav)
                cursor += pause_sec

        lines = [f"file '{str(p.resolve()).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for p in entries]
        list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(list_path),
                "-ar", str(sample_rate), "-ac", "1", "-c:a", "pcm_s16le",
                str(out_wav),
            ],
            check=True,
            timeout=timeout_sec,
        )

    actual_total = probe_stream_duration(out_wav, "a:0") or round(cursor, 3)
    return ranges, actual_total


def synthesize_beat_voiceover(
    tts_text: str,
    caption_text: str,
    out_wav: Path,
    voice: str | None = None,
    speed: float | None = None,
    max_attempts: int = 2,
    beat_label: str = "beat",
    log_fn: Callable[[str], None] | None = None,
) -> tuple[list[tuple[float, float, str]], float, str]:
    """Synthesize ONE full beat/chapter in a single Kokoro ONNX call and trim dead air.

    No edge-tts and no silent robotic fallback: raises RuntimeError if Kokoro cannot produce valid audio.
    Returns `(caption_cues, trimmed_duration_sec, engine_label)`.
    """
    import soundfile as sf

    chosen_voice, chosen_speed = normalize_voice_and_speed(voice, speed)
    spoken = _prepare_text_for_kokoro(tts_text or caption_text)
    display = re.sub(r"\s+", " ", (caption_text or tts_text or "").strip())
    if not spoken:
        raise ValueError(f"Cannot synthesize empty narration for {beat_label}.")

    def _log(msg: str) -> None:
        if log_fn:
            log_fn(msg)

    kokoro = _load_kokoro()
    lang = _voice_lang_for(chosen_voice)
    last_reason = "unknown"
    out_wav.parent.mkdir(parents=True, exist_ok=True)

    for attempt in range(1, max_attempts + 1):
        try:
            with tempfile.TemporaryDirectory(prefix="kokoro_beat_") as tmp_dir:
                raw_wav = Path(tmp_dir) / "raw.wav"
                samples, sample_rate = kokoro.create(
                    spoken,
                    voice=chosen_voice,
                    speed=chosen_speed,
                    lang=lang,
                )
                sf.write(str(raw_wav), samples, sample_rate)
                raw_dur = probe_stream_duration(raw_wav, "a:0")
                trim_silence_ffmpeg(raw_wav, out_wav)

                ok, trimmed_dur, reason = is_voiceover_valid(out_wav, display or spoken)
                if ok:
                    cues = build_weighted_caption_cues(display, trimmed_dur)
                    _log(
                        f"  [kokoro] {beat_label}: voice={chosen_voice} speed={chosen_speed:.2f} "
                        f"raw={raw_dur:.2f}s trimmed={trimmed_dur:.2f}s"
                    )
                    return clamp_cues_to_audio_duration(cues, trimmed_dur), trimmed_dur, f"kokoro:{chosen_voice}@{chosen_speed:.2f}"
                last_reason = f"attempt {attempt}: {reason}"
                _log(f"  [kokoro] Rejected {beat_label} ({last_reason}); retrying...")
        except Exception as exc:
            last_reason = f"attempt {attempt}: {str(exc)[:140]}"
            _log(f"  [kokoro] Error on {beat_label} ({last_reason}); retrying...")

    raise RuntimeError(
        f"Kokoro ONNX synthesis failed for {beat_label} (voice={chosen_voice}, speed={chosen_speed}): {last_reason}. "
        "No robotic fallback was used."
    )


async def synthesize_reliable_voiceover(
    text: str,
    out_mp3: Path,
    preferred_voice: str = DEFAULT_KOKORO_VOICE,
    speed: float = DEFAULT_KOKORO_SPEED,
    caption_text: str | None = None,
    log_fn: Callable[[str], None] | None = None,
    **_: Any,
) -> tuple[list[tuple[float, float, str]], float, str]:
    """Compatibility wrapper backed strictly by Kokoro ONNX + silence trim + studio vocal chain (no edge-tts)."""
    with tempfile.TemporaryDirectory(prefix="vo_wrap_") as tmp_dir:
        trimmed_wav = Path(tmp_dir) / "trimmed.wav"
        cues, dur, engine = synthesize_beat_voiceover(
            tts_text=text,
            caption_text=caption_text or text,
            out_wav=trimmed_wav,
            voice=preferred_voice,
            speed=speed,
            log_fn=log_fn,
        )
        apply_studio_vocal_chain(trimmed_wav, out_mp3)
        final_dur = probe_stream_duration(out_mp3, "a:0") or dur
        return clamp_cues_to_audio_duration(cues, final_dur), final_dur, engine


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
