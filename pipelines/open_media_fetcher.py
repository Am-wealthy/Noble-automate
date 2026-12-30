#!/usr/bin/env python3
"""Open Media Fetcher — Precision Exact-Match Videos First + Verified High-Res Images & Wikimedia SFX.

Strict anti-off-topic rule:
  Every visual candidate (video OR image) MUST pass an exact-subject relevance gate
  against its OWN metadata (title, description, tags, URL slug, Wikimedia categories) —
  NEVER against the search query string we sent.

  If NO video matches the exact requested subject (e.g., Bora Bora, Santorini, Amur Leopard,
  Antilia), the fetcher REJECTS unrelated stock/NASA videos and cleanly switches to a
  VERIFIED exact-match high-resolution photo (including the exact Wikipedia lead image).

Priority order:
  - Space / astronomy / rocket topics:
      1. Exact-match video: NASA -> Wikimedia -> Pixabay -> Pexels
      2. Exact-match high-res image: NASA -> Wikipedia -> Wikimedia -> Pixabay -> Pexels
  - Real-world Earth / places / animals / buildings / nature topics (default):
      1. Exact-match video: Wikimedia -> Pixabay -> Pexels -> NASA
      2. Exact-match high-res image: Wikipedia -> Wikimedia -> Pixabay -> Pexels -> NASA

Priority order for sound effects (SFX):
  1. Wikimedia Commons short audio clips (`filetype:audio`, duration <= 15s)
  2. NASA audio clips (`media_type=audio`)
  3. Optional Freesound API preview MP3 (`FREESOUND_API_KEY`)
  4. Local FFmpeg-synthesized WAV fallback (whoosh/impact/chime/tick/rumble)

CLI test usage:
    python pipelines/open_media_fetcher.py --query "Santorini" --subject "Santorini" --sfx "whoosh" --out output/open_media
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlencode, urlparse
from urllib.request import Request, urlopen

NASA_SEARCH_URL = "https://images-api.nasa.gov/search"
WIKIMEDIA_API_URL = "https://commons.wikimedia.org/w/api.php"
WIKIPEDIA_API_URL = "https://en.wikipedia.org/w/api.php"
PIXABAY_VIDEO_URL = "https://pixabay.com/api/videos/"
PIXABAY_IMAGE_URL = "https://pixabay.com/api/"
PEXELS_VIDEO_URL = "https://api.pexels.com/videos/search"
PEXELS_IMAGE_URL = "https://api.pexels.com/v1/search"
FREESOUND_SEARCH_URL = "https://freesound.org/apiv2/search/text/"

USER_AGENT = "DocuStreamStudio/1.1 (https://github.com/docustream-studio; open-media-fetcher)"
REQUEST_TIMEOUT_SEC = 8
MAX_VIDEO_BYTES = 35 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_SFX_DURATION_SEC = 15.0

ALLOWED_HOST_SUFFIXES = (
    "nasa.gov",
    "wikimedia.org",
    "wikipedia.org",
    "pixabay.com",
    "cdn.pixabay.com",
    "pexels.com",
    "api.pexels.com",
    "videos.pexels.com",
    "images.pexels.com",
    "freesound.org",
    "cdn.freesound.org",
)

STOPWORDS = frozenset({
    "a", "an", "the", "of", "in", "on", "at", "to", "for", "from", "with", "by", "and", "or",
    "is", "are", "was", "were", "be", "been", "as", "into", "over", "under", "near", "around",
    "most", "best", "top", "world", "earth", "planet", "place", "places", "video", "videos",
    "clip", "footage", "hd", "4k", "view", "aerial", "drone", "closeup", "close", "up", "shot",
    "stock", "image", "photo", "picture", "high", "resolution", "beautiful", "amazing", "incredible",
    "famous", "largest", "biggest", "tallest", "highest", "deepest", "smallest", "fastest", "rarest",
    "oldest", "expensive", "dangerous", "weirdest", "strangest", "extraordinary", "extreme",
})

# Non-scenic / junk Wikimedia & stock file terms to reject for visual countdowns & B-roll
REJECT_VISUAL_TERMS = (
    "locator map", "range map", "distribution map", "blank map", "relief map", "political map",
    "world map", "orthographic", "coat of arms", "flag of", "seal of", "emblem of", "logo of",
    "icon", "svg", "diagram", "chart", "graph", "infographic", "poster", "brochure", "book cover",
    "newspaper", "magazine", "signature", "autograph", "postage stamp", "stamp ", "banknote", "coin ",
    "plaque", "manuscript", "scanned page", "document", "blueprint", "floor plan", "schema",
    "pronunciation", "spoken article", "listen to", "anthem", "press conference", "media briefing",
    "news briefing", "interview", "speech by", "lecture by", "webinar", "podcast", "panel discussion",
    "town hall", "committee hearing", "oral history", "symposium", "keynote", "audio only",
)

# Precompiled word-boundary regexes so "icon" never rejects "iconic" and "graph" never rejects "photograph"/"geography"!
_REJECT_VISUAL_PATTERNS = tuple(
    (bad.strip(), re.compile(rf"\b{re.escape(bad.strip())}\b"))
    for bad in REJECT_VISUAL_TERMS
    if bad.strip()
)

SPACE_KEYWORDS = (
    "space", "nasa", "planet", "planets", "galaxy", "galaxies", "nebula", "star", "stars",
    "moon", "lunar", "mars", "jupiter", "saturn", "venus", "mercury", "neptune", "uranus",
    "pluto", "comet", "asteroid", "black hole", "supernova", "telescope", "hubble", "jwst",
    "james webb", "rocket", "launch", "spacecraft", "satellite", "orbit", "apollo", "iss",
    "space station", "astronaut", "solar", "sun", "eclipse", "cosmos", "universe", "exoplanet",
)


def is_space_topic(text: str) -> bool:
    """Return True when a topic/query is genuinely about space, astronomy, rockets, or NASA."""
    lower = f" {re.sub(r'[^a-z0-9]+', ' ', (text or '').lower()).strip()} "
    return any(f" {kw} " in lower for kw in SPACE_KEYWORDS)


def _normalize_open_media_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
    except Exception:
        return ""
    host = (parsed.hostname or "").lower()
    if not host or not any(host == suffix or host.endswith(f".{suffix}") for suffix in ALLOWED_HOST_SUFFIXES):
        return ""
    if parsed.scheme == "http":
        return "https://" + raw[len("http://"):]
    return raw if parsed.scheme == "https" else ""


def _is_safe_https_url(url: str) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
    except Exception:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in ALLOWED_HOST_SUFFIXES)


def _clean_query(query: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s\-']", " ", str(query or ""))).strip()[:120]


def _normalize_text(text: str) -> str:
    """Lowercase alphanumeric tokens separated by single spaces."""
    s = unquote(str(text or ""))
    s = re.sub(r"[_\-\./,:;!?()\[\]{}\"'`]+", " ", s.lower())
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _extract_core_tokens(text: str) -> list[str]:
    """Extract distinguishing content tokens (preserving proper nouns & numbers, removing fluff)."""
    norm = _normalize_text(text)
    raw_tokens = [t for t in norm.split() if len(t) >= 2]
    core: list[str] = []
    seen: set[str] = set()
    for t in raw_tokens:
        if t in STOPWORDS or t in seen:
            continue
        seen.add(t)
        core.append(t)
    # Fallback: if everything was a stopword, keep non-trivial original tokens
    if not core:
        for t in raw_tokens:
            if t not in seen:
                seen.add(t)
                core.append(t)
    return core


def _extract_url_slug_text(url: str) -> str:
    """Extract descriptive words from Pexels/Wikimedia URL path (never numeric IDs or hashes)."""
    try:
        path = unquote(urlparse(str(url or "")).path or "")
    except Exception:
        return ""
    slug = re.sub(r"\.[a-z0-9]{2,5}$", "", path.rstrip("/").split("/")[-1], flags=re.IGNORECASE)
    slug = re.sub(r"[-_]+", " ", slug)
    # Drop pure numeric IDs and short hex tokens
    parts = [p for p in slug.split() if not p.isdigit() and len(p) >= 2]
    return " ".join(parts)


def _token_matches_text(token: str, norm_text: str, word_set: set[str]) -> bool:
    """Exact word match, plural-safe match, or safe >=5-char prefix match."""
    if token in word_set:
        return True
    if len(token) >= 4:
        if f"{token}s" in word_set or f"{token}es" in word_set:
            return True
        if token.endswith("s") and token[:-1] in word_set:
            return True
    if len(token) >= 5:
        for w in word_set:
            if len(w) >= 5 and (w.startswith(token) or (len(token) >= 6 and token.startswith(w) and len(w) >= 5)):
                return True
    return False


def _is_rejected_visual(item: dict[str, Any], subject_text: str) -> bool:
    """Reject maps, flags, logos, diagrams, speeches, interviews, etc. unless the subject asks for them.

    Uses strict word-boundary matching so words like 'photograph', 'photographed',
    'oceanography', 'geographic', or 'iconic' are NEVER falsely rejected!
    """
    meta = _normalize_text(item.get("raw_meta_text") or "")
    title = _normalize_text(item.get("title") or "")
    url_lower = str(item.get("url") or "").lower()
    subj_norm = _normalize_text(subject_text)

    if url_lower.endswith((".svg", ".pdf", ".tif", ".tiff", ".gif")):
        return True
    if re.search(r"\blocator\b", title) and not re.search(r"\blocator\b", subj_norm):
        return True

    combined = f"{title} {meta}"
    for bad_clean, pattern in _REJECT_VISUAL_PATTERNS:
        if pattern.search(combined) and not re.search(rf"\b{re.escape(bad_clean)}\b", subj_norm):
            return True

    # On Wikimedia/NASA, standalone "map" or "flag" in the filename title is almost never scenic footage
    if re.search(r"\b(map|flag|logo|emblem|chart|diagram|vector|stamp|coin|badge|coat)\b", title):
        if not re.search(r"\b(map|flag|logo|emblem|chart|diagram|stamp|coin|badge|coat)\b", subj_norm):
            return True

    # Avoid giant talking-head NASA briefings/interviews on non-space topics
    if item.get("source") == "nasa" and not is_space_topic(subject_text):
        if re.search(r"\b(briefing|conference|interview|panel|administrator|hearing|meeting|ceremony)\b", combined):
            return True

    return False


def score_media_relevance(
    item: dict[str, Any],
    required_subject: str,
    alternate_names: list[str] | None = None,
    must_match_terms: list[str] | None = None,
    forbidden_terms: list[str] | None = None,
    topic_context: str = "",
) -> tuple[bool, float, str]:
    """Strictly verify that a candidate video or image ACTUALLY depicts `required_subject`.

    Returns `(is_match, score_0_to_1, reason)`.
    Never trusts the search query string — ONLY the candidate's own metadata!
    """
    subject = (required_subject or "").strip()
    if not subject:
        return True, 0.5, "no subject restriction"

    # Build candidate's honest metadata text (title + description + tags + categories + URL slug)
    meta_parts = [
        str(item.get("raw_meta_text") or ""),
        str(item.get("title") or ""),
        str(item.get("description") or ""),
        str(item.get("categories") or ""),
        _extract_url_slug_text(str(item.get("page_url") or "")),
    ]
    # Only include file URL slug for Wikimedia/NASA where filenames describe the actual object
    if item.get("source") in ("wikimedia", "wikipedia", "nasa"):
        meta_parts.append(_extract_url_slug_text(str(item.get("url") or "")))

    meta_norm = _normalize_text(" ".join(meta_parts))
    title_norm = _normalize_text(
        f"{item.get('title') or ''} {_extract_url_slug_text(str(item.get('page_url') or ''))}"
    )
    if not meta_norm:
        return False, 0.0, "empty metadata"

    if _is_rejected_visual(item, f"{subject} {topic_context}"):
        return False, 0.0, "rejected non-scenic/junk visual type"

    # Explicit forbidden terms (e.g., avoid unrelated homonyms)
    if forbidden_terms:
        for bad in forbidden_terms:
            bn = _normalize_text(bad)
            if bn and re.search(rf"\b{re.escape(bn)}\b", meta_norm):
                return False, 0.0, f"hit forbidden term '{bn}'"

    word_set = set(meta_norm.split())
    title_word_set = set(title_norm.split())

    # Evaluate primary subject name and any alternate canonical names (e.g., Wikipedia title or pre-comma name)
    name_candidates: list[str] = [subject]
    if "," in subject:
        primary_before_comma = subject.split(",", 1)[0].strip()
        if len(primary_before_comma) >= 3:
            name_candidates.append(primary_before_comma)
    for alt in (alternate_names or []):
        a = str(alt or "").strip()
        if a and a.lower() not in {x.lower() for x in name_candidates}:
            name_candidates.append(a)

    # Check if this is an EXACT canonical Wikipedia article match (e.g. Wikipedia page titled "Cheetah" or "Buckingham Palace")
    raw_title_only = _normalize_text(str(item.get("title") or ""))
    is_exact_wiki_article = item.get("source") == "wikipedia" and any(
        raw_title_only == _normalize_text(c) for c in name_candidates if _normalize_text(c)
    )

    # Check explicit must_match_terms if Gemini provided distinguishing anchors.
    # (For an exact canonical Wikipedia article whose title already equals the subject, don't let an overly narrow extra word reject the real lead photo.)
    if must_match_terms and not is_exact_wiki_article:
        clean_must = [t for m in must_match_terms for t in _extract_core_tokens(m)]
        clean_must = list(dict.fromkeys(clean_must))
        if clean_must:
            must_hits = sum(1 for t in clean_must if _token_matches_text(t, meta_norm, word_set))
            if must_hits < len(clean_must):
                return False, 0.0, f"missing must-match term ({must_hits}/{len(clean_must)} of {clean_must})"

    best_score = 0.0
    best_ok = False
    best_reason = "no subject match"

    for cand in name_candidates:
        cand_norm = _normalize_text(cand)
        core = _extract_core_tokens(cand)
        if not core:
            continue

        phrase_in_title = len(cand_norm) >= 4 and f" {cand_norm} " in f" {title_norm} "
        phrase_in_meta = len(cand_norm) >= 4 and f" {cand_norm} " in f" {meta_norm} "

        hits_meta = sum(1 for t in core if _token_matches_text(t, meta_norm, word_set))
        hits_title = sum(1 for t in core if _token_matches_text(t, title_norm, title_word_set))

        # Strict minimum coverage threshold by subject specificity:
        #   - 1 core token (e.g. "Santorini", "Monaco", "Vaquita"): MUST match (1/1)
        #   - 2 core tokens (e.g. "Amur Leopard", "Villa Leopolda", "Machu Picchu"): ALL 2 MUST match (2/2)!
        #   - 3+ core tokens (e.g. "Great Barrier Reef", "Golden Gate Bridge"): >= ceil(0.75 * N)
        n = len(core)
        if n <= 2:
            needed = n
        else:
            needed = math.ceil(n * 0.75)

        ratio_meta = hits_meta / n
        ratio_title = hits_title / n
        ok = (phrase_in_title or phrase_in_meta or hits_meta >= needed)

        # For comma-split short primary names (like "Antilia" from "Antilia, Mumbai"),
        # require an exact match in the title or full phrase to stay safe.
        if cand != subject and n == 1 and hits_title == 0 and not phrase_in_meta:
            ok = False

        # For repeated-word names like "Bora Bora", verify the phrase actually appears!
        raw_parts = cand_norm.split()
        if len(raw_parts) >= 2 and len(set(raw_parts)) == 1 and not phrase_in_meta:
            ok = False

        score = ratio_meta * 0.55 + ratio_title * 0.25
        if phrase_in_title:
            score += 0.20
        elif phrase_in_meta:
            score += 0.12
        # Bonus if Wikipedia/Wikimedia exact lead image
        if item.get("source") == "wikipedia":
            score += 0.08
        score = min(1.0, round(score, 3))

        # Penalize NASA non-space matches unless the exact phrase is genuinely in title
        if item.get("source") == "nasa" and not is_space_topic(f"{subject} {topic_context}") and not phrase_in_title:
            ok = False
            reason = f"nasa non-space video/image '{item.get('title', '')[:40]}' lacked exact title phrase"
        else:
            reason = f"matched {hits_meta}/{n} core tokens (title {hits_title}/{n}, phrase={phrase_in_meta})"

        if ok and (not best_ok or score > best_score):
            best_ok = True
            best_score = score
            best_reason = reason
        elif not best_ok and score > best_score:
            best_score = score
            best_reason = reason

    return best_ok, best_score, best_reason


def _pick_nasa_video_url(asset_items: list[str]) -> str:
    """Choose the highest-quality practical MP4 rendition from a NASA manifest (upgrading http->https)."""
    mp4s = [
        norm for u in asset_items if isinstance(u, str) and (norm := _normalize_open_media_url(u)).lower().endswith(".mp4")
    ]
    if not mp4s:
        return ""
    for tag in ("~large.mp4", "~medium.mp4", "~orig.mp4", "~small.mp4", "~mobile.mp4", "~preview.mp4"):
        for u in mp4s:
            if tag in u.lower():
                return u
    return mp4s[0]


def _pick_nasa_image_url(asset_items: list[str], fallback_href: str = "") -> str:
    imgs = [
        norm
        for u in asset_items
        if isinstance(u, str) and (norm := _normalize_open_media_url(u)).lower().endswith((".jpg", ".jpeg", ".png"))
    ]
    for tag in ("~large.", "~orig.", "~medium."):
        for u in imgs:
            if tag in u.lower():
                return u
    if imgs:
        return imgs[0]
    return _normalize_open_media_url(fallback_href)


def _http_get_json(url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> Any:
    if not _is_safe_https_url(url):
        raise ValueError(f"Blocked unsafe URL: {url}")
    full_url = f"{url}?{urlencode(params)}" if params else url
    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    req = Request(full_url, headers=req_headers)
    with urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def search_nasa_media(query: str, media_type: str, limit: int = 8) -> list[dict[str, Any]]:
    """Search NASA Image and Video Library ('video', 'image', or 'audio'). No API key required."""
    q = _clean_query(query)
    if not q or media_type not in ("video", "image", "audio"):
        return []
    try:
        payload = _http_get_json(
            NASA_SEARCH_URL,
            params={"q": q, "media_type": media_type, "page_size": max(1, min(15, limit))},
        )
    except Exception:
        return []

    items = ((payload.get("collection") or {}).get("items") or [])[:limit]
    results: list[dict[str, Any]] = []
    for item in items:
        data_list = item.get("data") or []
        if not data_list:
            continue
        meta = data_list[0]
        title = str(meta.get("title") or "").strip()
        desc = re.sub(r"\s+", " ", str(meta.get("description") or "")).strip()[:280]
        keywords = " ".join(str(k) for k in (meta.get("keywords") or []) if k)
        raw_meta = f"{title} {desc} {keywords}".strip()
        links = item.get("links") or []
        thumb = next(
            (norm for l in links if l.get("render") == "image" and (norm := _normalize_open_media_url(str(l.get("href") or "")))),
            "",
        )
        manifest_url = _normalize_open_media_url(str(item.get("href") or ""))
        download_url = ""
        if manifest_url:
            try:
                manifest = _http_get_json(manifest_url)
                if isinstance(manifest, list):
                    if media_type == "video":
                        download_url = _pick_nasa_video_url(manifest)
                    elif media_type == "image":
                        download_url = _pick_nasa_image_url(manifest, thumb)
                    else:
                        download_url = next(
                            (
                                norm
                                for u in manifest
                                if isinstance(u, str)
                                and (norm := _normalize_open_media_url(u)).lower().endswith((".mp3", ".wav", ".ogg", ".m4a"))
                            ),
                            "",
                        )
            except Exception:
                download_url = thumb if media_type == "image" else ""
        elif media_type == "image":
            download_url = thumb

        if not download_url or not _is_safe_https_url(download_url):
            continue
        results.append(
            {
                "id": f"nasa:{meta.get('nasa_id') or hashlib.sha1(download_url.encode()).hexdigest()[:10]}",
                "title": title,
                "description": desc,
                "raw_meta_text": raw_meta,
                "source": "nasa",
                "media_type": media_type,
                "url": download_url,
                "thumbnail_url": thumb or (download_url if media_type == "image" else ""),
                "license": "Public Domain (NASA)",
                "duration_sec": 0.0,
            }
        )
    return results


def _extract_wiki_pages_to_items(pages: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for page in pages:
        if page.get("missing") is not None:
            continue
        title = str(page.get("title") or "").strip()
        desc = str(page.get("description") or "").strip()
        orig = page.get("original") or {}
        thumb = page.get("thumbnail") or {}
        orig_url = _normalize_open_media_url(str(orig.get("source") or ""))
        thumb_url = _normalize_open_media_url(str(thumb.get("source") or ""))
        orig_w = int(orig.get("width") or 0)
        orig_h = int(orig.get("height") or 0)
        thumb_w = int(thumb.get("width") or 0)
        thumb_h = int(thumb.get("height") or 0)

        # Prefer crisp 1600px thumbnail when available (faster, avoids Wikimedia 429/timeout on huge raw images)
        if thumb_url and thumb_url.lower().endswith((".jpg", ".jpeg", ".png", ".webp")) and (thumb_w >= 800 or orig_w > 2200 or not orig_url):
            url, w, h = thumb_url, thumb_w or orig_w, thumb_h or orig_h
        else:
            url, w, h = orig_url or thumb_url, orig_w or thumb_w, orig_h or thumb_h

        if not url or not _is_safe_https_url(url):
            continue
        lower_url = url.lower()
        if not lower_url.endswith((".jpg", ".jpeg", ".png", ".webp")):
            if thumb_url and thumb_url.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                url, w, h = thumb_url, thumb_w or w, thumb_h or h
            else:
                continue
        if w and w < 600:
            continue

        results.append(
            {
                "id": f"wikipedia:{page.get('pageid') or hashlib.sha1(url.encode()).hexdigest()[:10]}",
                "title": title,
                "description": desc,
                "raw_meta_text": f"{title} {desc}".strip(),
                "source": "wikipedia",
                "media_type": "image",
                "url": url,
                "fallback_url": orig_url if (orig_url and orig_url != url and orig_url.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))) else "",
                "thumbnail_url": thumb_url or url,
                "license": "Wikimedia / Wikipedia Commons",
                "duration_sec": 0.0,
                "width": w,
                "height": h,
            }
        )
        if len(results) >= limit:
            break
    return results


def search_wikipedia_lead_image(query: str, limit: int = 3) -> list[dict[str, Any]]:
    """Fetch the exact canonical high-resolution lead photograph from English Wikipedia.

    Tries exact article lookup (`titles=...&redirects=1`) first, then falls back to `generator=search`.
    """
    q = _clean_query(query)
    if not q:
        return []
    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    # 1. Exact article lookup with automatic redirects (e.g. "Buckingham Palace", "Cheetah", "Monaco")
    try:
        exact_payload = _http_get_json(
            WIKIPEDIA_API_URL,
            params={
                "action": "query",
                "format": "json",
                "titles": q,
                "redirects": "1",
                "prop": "pageimages|description",
                "piprop": "original|thumbnail",
                "pithumbsize": "1600",
                "pilicense": "any",
            },
        )
        exact_pages = list(((exact_payload.get("query") or {}).get("pages") or {}).values())
        for item in _extract_wiki_pages_to_items(exact_pages, limit):
            if item["id"] not in seen_ids:
                seen_ids.add(item["id"])
                results.append(item)
    except Exception:
        pass

    if len(results) >= limit:
        return results[:limit]

    # 2. Search fallback for alternate phrasings or sub-topics
    try:
        payload = _http_get_json(
            WIKIPEDIA_API_URL,
            params={
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrsearch": q,
                "gsrnamespace": "0",
                "gsrlimit": max(1, min(6, limit + 2)),
                "redirects": "1",
                "prop": "pageimages|description",
                "piprop": "original|thumbnail",
                "pithumbsize": "1600",
                "pilicense": "any",
            },
        )
        pages = list(((payload.get("query") or {}).get("pages") or {}).values())
        pages.sort(key=lambda p: int(p.get("index") or 99))
        for item in _extract_wiki_pages_to_items(pages, limit):
            if item["id"] not in seen_ids:
                seen_ids.add(item["id"])
                results.append(item)
                if len(results) >= limit:
                    break
    except Exception:
        pass
    return results


def search_wikimedia_media(query: str, media_type: str, limit: int = 8) -> list[dict[str, Any]]:
    """Search Wikimedia Commons for 'video', 'image', or 'audio' (SFX). No API key required."""
    q = _clean_query(query)
    if not q or media_type not in ("video", "image", "audio"):
        return []

    filetype_filter = {"video": "filetype:video", "image": "filetype:bitmap", "audio": "filetype:audio"}[media_type]
    suffix = " sound effect" if media_type == "audio" and "sound" not in q.lower() and "sfx" not in q.lower() else ""
    gsrsearch = f"{q}{suffix} {filetype_filter}"

    try:
        payload = _http_get_json(
            WIKIMEDIA_API_URL,
            params={
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrnamespace": "6",  # File: namespace
                "gsrlimit": max(1, min(20, limit * 2)),
                "gsrsearch": gsrsearch,
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata|duration",
                "iiurlwidth": "1600",
            },
        )
    except Exception:
        return []

    pages = list(((payload.get("query") or {}).get("pages") or {}).values())
    pages.sort(key=lambda p: int(p.get("index") or 99))
    results: list[dict[str, Any]] = []
    for page in pages:
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        url = str(info.get("url") or "").strip()
        mime = str(info.get("mime") or "").lower()
        size = int(info.get("size") or 0)
        duration = float(info.get("duration") or 0.0)
        if not _is_safe_https_url(url):
            continue

        if media_type == "video":
            if not (mime.startswith("video/") or url.lower().endswith((".mp4", ".webm", ".ogv"))):
                continue
            if size > MAX_VIDEO_BYTES:
                continue
        elif media_type == "image":
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                continue
            w = int(info.get("width") or 0)
            if w and w < 640:
                continue
            thumb_fallback = str(info.get("thumburl") or "").strip()
            # Prefer crisp 1600px JPEG/PNG thumbnail on large Wikimedia photos to avoid timeouts & 429s
            if (size > MAX_IMAGE_BYTES or w > 2200) and thumb_fallback and _is_safe_https_url(thumb_fallback):
                url = thumb_fallback
            elif size > MAX_IMAGE_BYTES:
                continue
        elif media_type == "audio":
            if not (mime.startswith("audio/") or url.lower().endswith((".ogg", ".wav", ".mp3", ".flac"))):
                continue
            if duration > MAX_SFX_DURATION_SEC or size > MAX_AUDIO_BYTES:
                continue

        extmeta = info.get("extmetadata") or {}
        lic = str((extmeta.get("LicenseShortName") or {}).get("value") or "Wikimedia Commons").strip()
        raw_desc = str((extmeta.get("ImageDescription") or {}).get("value") or "")
        desc = re.sub(r"<[^>]+>", "", raw_desc)
        desc = re.sub(r"\s+", " ", desc).strip()[:280]
        obj_name = re.sub(r"<[^>]+>", "", str((extmeta.get("ObjectName") or {}).get("value") or "")).strip()
        categories = str((extmeta.get("Categories") or {}).get("value") or "").replace("|", " ").strip()[:300]
        raw_title = str(page.get("title") or "").replace("File:", "").strip()
        clean_title = re.sub(r"\.[a-z0-9]{2,5}$", "", raw_title, flags=re.IGNORECASE).replace("_", " ").strip()
        thumb = str(info.get("thumburl") or (url if media_type == "image" else "")).strip()
        if thumb and not _is_safe_https_url(thumb):
            thumb = ""

        results.append(
            {
                "id": f"wikimedia:{page.get('pageid') or hashlib.sha1(url.encode()).hexdigest()[:10]}",
                "title": clean_title,
                "description": desc,
                "categories": categories,
                "raw_meta_text": f"{clean_title} {obj_name} {desc} {categories}".strip(),
                "source": "wikimedia",
                "media_type": media_type,
                "url": url,
                "thumbnail_url": thumb,
                "license": lic,
                "duration_sec": round(duration, 2),
                "width": int(info.get("width") or 0),
                "height": int(info.get("height") or 0),
                "mime": mime,
            }
        )
        if len(results) >= limit:
            break
    return results


def search_freesound_sfx(query: str, api_key: str, limit: int = 5) -> list[dict[str, Any]]:
    """Optional Freesound API SFX search (used only if FREESOUND_API_KEY is provided)."""
    q = _clean_query(query)
    key = (api_key or "").strip()
    if not q or not key:
        return []
    try:
        payload = _http_get_json(
            FREESOUND_SEARCH_URL,
            params={
                "query": q,
                "filter": f"duration:[0.2 TO {int(MAX_SFX_DURATION_SEC)}]",
                "fields": "id,name,previews,license,duration,description",
                "page_size": max(1, min(10, limit)),
                "token": key,
            },
        )
    except Exception:
        return []

    results: list[dict[str, Any]] = []
    for item in payload.get("results") or []:
        previews = item.get("previews") or {}
        url = str(previews.get("preview-hq-mp3") or previews.get("preview-lq-mp3") or "").strip()
        if not url or not _is_safe_https_url(url):
            continue
        results.append(
            {
                "id": f"freesound:{item.get('id')}",
                "title": str(item.get("name") or q).strip(),
                "description": re.sub(r"\s+", " ", str(item.get("description") or "")).strip()[:220],
                "source": "freesound",
                "media_type": "audio",
                "url": url,
                "thumbnail_url": "",
                "license": str(item.get("license") or "Freesound").strip(),
                "duration_sec": round(float(item.get("duration") or 0.0), 2),
            }
        )
    return results


def _pick_pixabay_video_url(videos_dict: dict[str, Any]) -> tuple[str, int, int]:
    """Choose the highest-quality MP4 rendition from Pixabay videos payload (large -> medium -> small)."""
    for tier in ("large", "medium", "small", "tiny"):
        entry = videos_dict.get(tier) or {}
        url = _normalize_open_media_url(str(entry.get("url") or ""))
        if url:
            return url, int(entry.get("width") or 0), int(entry.get("height") or 0)
    return "", 0, 0


def search_pixabay_media(
    query: str,
    media_type: str,
    api_key: str,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Search Pixabay HD videos or high-res images/3D illustrations (requires PIXABAY_API_KEY)."""
    q = _clean_query(query)
    key = (api_key or "").strip()
    if not q or not key or media_type not in ("video", "image"):
        return []

    params: dict[str, Any] = {
        "key": key,
        "q": q,
        "per_page": max(3, min(20, limit)),
        "safesearch": "true",
    }
    endpoint = PIXABAY_VIDEO_URL if media_type == "video" else PIXABAY_IMAGE_URL
    if media_type == "image":
        params["image_type"] = "photo"  # real photos for factual subjects (prevents off-topic cartoons)

    try:
        payload = _http_get_json(endpoint, params=params)
    except Exception:
        return []

    hits = (payload.get("hits") or [])[:limit]
    results: list[dict[str, Any]] = []
    for hit in hits:
        tags = str(hit.get("tags") or "").strip()
        page_url = str(hit.get("pageURL") or "").strip()
        if media_type == "video":
            videos = hit.get("videos") or {}
            url, width, height = _pick_pixabay_video_url(videos)
            thumb = _normalize_open_media_url(
                str((videos.get("large") or {}).get("thumbnail") or (videos.get("medium") or {}).get("thumbnail") or (videos.get("small") or {}).get("thumbnail") or "")
            )
            dur = float(hit.get("duration") or 0.0)
        else:
            url = _normalize_open_media_url(str(hit.get("largeImageURL") or hit.get("webformatURL") or ""))
            thumb = _normalize_open_media_url(str(hit.get("webformatURL") or url))
            width = int(hit.get("imageWidth") or 0)
            height = int(hit.get("imageHeight") or 0)
            dur = 0.0

        if not url:
            continue
        results.append(
            {
                "id": f"pixabay:{hit.get('id') or hashlib.sha1(url.encode()).hexdigest()[:10]}",
                "title": tags,
                "description": tags,
                "page_url": page_url,
                "raw_meta_text": f"{tags} {_extract_url_slug_text(page_url)}".strip(),
                "source": "pixabay",
                "media_type": media_type,
                "url": url,
                "thumbnail_url": thumb or (url if media_type == "image" else ""),
                "license": "Pixabay License",
                "duration_sec": round(dur, 2),
                "width": width,
                "height": height,
            }
        )
    return results


def search_pexels_media(
    query: str,
    media_type: str,
    api_key: str,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Search Pexels HD videos or high-res photos (requires PEXELS_API_KEY)."""
    q = _clean_query(query)
    key = (api_key or "").strip()
    if not q or not key or media_type not in ("video", "image"):
        return []

    endpoint = PEXELS_VIDEO_URL if media_type == "video" else PEXELS_IMAGE_URL
    params: dict[str, Any] = {
        "query": q,
        "per_page": max(3, min(15, limit)),
    }
    try:
        payload = _http_get_json(endpoint, params=params, headers={"Authorization": key})
    except Exception:
        return []

    results: list[dict[str, Any]] = []
    if media_type == "video":
        for vid in (payload.get("videos") or [])[:limit]:
            files = [
                f
                for f in (vid.get("video_files") or [])
                if f.get("file_type") == "video/mp4" and _normalize_open_media_url(str(f.get("link") or ""))
            ]
            if not files:
                continue
            files.sort(
                key=lambda f: (
                    0 if 1080 <= max(int(f.get("width") or 0), int(f.get("height") or 0)) <= 2000 else 1,
                    abs(max(int(f.get("width") or 0), int(f.get("height") or 0)) - 1920),
                )
            )
            chosen = files[0]
            url = _normalize_open_media_url(str(chosen.get("link") or ""))
            if not url:
                continue
            page_url = str(vid.get("url") or "").strip()
            slug_title = _extract_url_slug_text(page_url)
            thumb = _normalize_open_media_url(str(vid.get("image") or ""))
            results.append(
                {
                    "id": f"pexels:{vid.get('id') or hashlib.sha1(url.encode()).hexdigest()[:10]}",
                    # HONEST metadata: real Pexels slug only — NEVER echo search query `q`!
                    "title": slug_title,
                    "description": slug_title,
                    "page_url": page_url,
                    "raw_meta_text": slug_title,
                    "source": "pexels",
                    "media_type": "video",
                    "url": url,
                    "thumbnail_url": thumb,
                    "license": "Pexels License",
                    "duration_sec": round(float(vid.get("duration") or 0.0), 2),
                    "width": int(chosen.get("width") or 0),
                    "height": int(chosen.get("height") or 0),
                }
            )
    else:
        for photo in (payload.get("photos") or [])[:limit]:
            src = photo.get("src") or {}
            url = _normalize_open_media_url(
                str(src.get("large2x") or src.get("original") or src.get("large") or "")
            )
            if not url:
                continue
            page_url = str(photo.get("url") or "").strip()
            alt = str(photo.get("alt") or "").strip()
            slug_text = _extract_url_slug_text(page_url)
            thumb = _normalize_open_media_url(str(src.get("large") or src.get("medium") or url))
            results.append(
                {
                    "id": f"pexels:{photo.get('id') or hashlib.sha1(url.encode()).hexdigest()[:10]}",
                    "title": alt or slug_text,
                    "description": alt,
                    "page_url": page_url,
                    "raw_meta_text": f"{alt} {slug_text}".strip(),
                    "source": "pexels",
                    "media_type": "image",
                    "url": url,
                    "thumbnail_url": thumb,
                    "license": "Pexels License",
                    "duration_sec": 0.0,
                    "width": int(photo.get("width") or 0),
                    "height": int(photo.get("height") or 0),
                }
            )
    return results


def rank_visual_results_videos_first(
    items: list[dict[str, Any]],
    space_mode: bool = False,
) -> list[dict[str, Any]]:
    """Order verified items: ALL videos first, then verified high-res images (Wikipedia lead photo prioritized for exactness)."""
    if space_mode:
        order = {
            ("nasa", "video"): 0,
            ("wikimedia", "video"): 1,
            ("pixabay", "video"): 2,
            ("pexels", "video"): 3,
            ("nasa", "image"): 4,
            ("wikipedia", "image"): 5,
            ("wikimedia", "image"): 6,
            ("pixabay", "image"): 7,
            ("pexels", "image"): 8,
        }
    else:
        order = {
            ("wikimedia", "video"): 0,
            ("pixabay", "video"): 1,
            ("pexels", "video"): 2,
            ("nasa", "video"): 3,
            ("wikipedia", "image"): 4,
            ("wikimedia", "image"): 5,
            ("pixabay", "image"): 6,
            ("pexels", "image"): 7,
            ("nasa", "image"): 8,
        }
    return sorted(
        items,
        key=lambda x: (
            0 if x.get("media_type") == "video" else 1,
            -round(float(x.get("relevance_score") or 0.0), 2),
            order.get((x.get("source", ""), x.get("media_type", "")), 9),
            -(int(x.get("width") or 0) * int(x.get("height") or 0)),
        ),
    )


def search_open_visual_media(
    query: str,
    limit_per_bucket: int = 6,
    pixabay_api_key: str = "",
    pexels_api_key: str = "",
    space_mode: bool | None = None,
) -> list[dict[str, Any]]:
    """Fetch Wikimedia, NASA, Pixabay, Pexels & Wikipedia media in parallel, ordered videos-first."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    pixa_key = (pixabay_api_key or os.getenv("PIXABAY_API_KEY", "")).strip()
    pex_key = (pexels_api_key or os.getenv("PEXELS_API_KEY", "")).strip()
    use_space = is_space_topic(query) if space_mode is None else space_mode

    tasks: list[Any] = [
        lambda: search_wikimedia_media(query, "video", limit=limit_per_bucket),
        lambda: search_wikipedia_lead_image(query, limit=3),
        lambda: search_wikimedia_media(query, "image", limit=limit_per_bucket),
    ]
    if pixa_key:
        tasks.append(lambda: search_pixabay_media(query, "video", pixa_key, limit=limit_per_bucket))
        tasks.append(lambda: search_pixabay_media(query, "image", pixa_key, limit=limit_per_bucket))
    if pex_key:
        tasks.append(lambda: search_pexels_media(query, "video", pex_key, limit=limit_per_bucket))
        tasks.append(lambda: search_pexels_media(query, "image", pex_key, limit=limit_per_bucket))
    if use_space:
        tasks.append(lambda: search_nasa_media(query, "video", limit=limit_per_bucket))
        tasks.append(lambda: search_nasa_media(query, "image", limit=limit_per_bucket))

    collected: list[dict[str, Any]] = []
    pool = ThreadPoolExecutor(max_workers=min(6, len(tasks)))
    try:
        futs = [pool.submit(fn) for fn in tasks]
        try:
            for fut in as_completed(futs, timeout=16):
                try:
                    res = fut.result()
                    if res:
                        collected.extend(res)
                except Exception:
                    continue
        except TimeoutError:
            pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return rank_visual_results_videos_first(collected, space_mode=use_space)


def search_open_sfx(query: str, freesound_api_key: str = "", limit: int = 6) -> list[dict[str, Any]]:
    """Fetch short SFX clips from Wikimedia Commons first, then NASA audio and optional Freesound."""
    items = search_wikimedia_media(query, "audio", limit=limit)
    if len(items) < limit:
        items.extend(search_nasa_media(query, "audio", limit=limit - len(items)))
    if len(items) < limit and freesound_api_key:
        items.extend(search_freesound_sfx(query, freesound_api_key, limit=limit - len(items)))
    return items


def _download_file(url: str, dest: Path, max_bytes: int, deadline: float | None = None) -> Path:
    import time
    from urllib.error import HTTPError

    if not _is_safe_https_url(url):
        raise ValueError(f"Blocked unsafe download URL: {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    host = (urlparse(url).hostname or "").lower()
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if host.endswith("wikimedia.org") or host.endswith("wikipedia.org"):
        headers["Referer"] = "https://commons.wikimedia.org/"

    last_err: Exception | None = None
    for attempt in range(2):
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError(f"Download budget exceeded for {url}")
        try:
            req = Request(url, headers=headers)
            with urlopen(req, timeout=15) as resp:
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit() and int(cl) > max_bytes:
                    raise ValueError(f"File Content-Length {cl} exceeds limit {max_bytes}")
                total = 0
                with open(dest, "wb") as fh:
                    while True:
                        if deadline is not None and time.monotonic() >= deadline:
                            fh.close()
                            dest.unlink(missing_ok=True)
                            raise TimeoutError(f"Download stalled past budget for {url}")
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            fh.close()
                            dest.unlink(missing_ok=True)
                            raise ValueError(f"File exceeded max allowed size ({max_bytes} bytes)")
                        fh.write(chunk)
            if not dest.is_file() or dest.stat().st_size < 1024:
                dest.unlink(missing_ok=True)
                raise RuntimeError("Downloaded file is empty or too small")
            return dest
        except HTTPError as exc:
            last_err = exc
            dest.unlink(missing_ok=True)
            if exc.code in (429, 500, 502, 503, 504) and attempt == 0:
                if deadline is not None and time.monotonic() + 1.5 >= deadline:
                    raise
                time.sleep(1.0)
                continue
            raise
        except TimeoutError:
            raise
        except Exception as exc:
            last_err = exc
            dest.unlink(missing_ok=True)
            if attempt == 0:
                if deadline is not None and time.monotonic() + 1.0 >= deadline:
                    raise
                time.sleep(0.4)
                continue
            raise
    raise last_err or RuntimeError(f"Failed to download {url}")


def _is_valid_video_file(path: Path) -> bool:
    """Confirm a downloaded video file has a valid readable video stream (prevents -stream_loop hangs)."""
    try:
        res = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=codec_type,width,height",
                "-of", "csv=p=0",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return res.returncode == 0 and "video" in res.stdout.strip().lower()
    except Exception:
        return True  # if ffprobe is unavailable locally, don't falsely reject


def fetch_best_visual_media(
    queries: list[str],
    out_dir: Path,
    used_urls: set[str] | None = None,
    pixabay_api_key: str = "",
    pexels_api_key: str = "",
    required_subject: str = "",
    alternate_names: list[str] | None = None,
    must_match_terms: list[str] | None = None,
    forbidden_terms: list[str] | None = None,
    topic_context: str = "",
    max_budget_sec: float = 40.0,
) -> dict[str, Any] | None:
    """Download the best EXACT-MATCH visual for `required_subject` within a strict time budget.

    Strategy:
      1. Search all provided queries in parallel across video & image sources (NASA only for space topics).
      2. STRICTLY filter EVERY candidate with `score_media_relevance` against its own metadata.
      3. Pick the highest-scoring EXACT-MATCH VIDEO first.
      4. If NO video passes the exact-match gate, switch cleanly to the highest-scoring
         EXACT-MATCH high-resolution IMAGE (Wikipedia lead photo / Wikimedia / Pixabay / Pexels).
      5. Never return an unrelated stock or NASA video, and never hang past `max_budget_sec`!
    """
    import time

    started = time.monotonic()
    search_deadline = started + min(22.0, max_budget_sec * 0.55)
    total_deadline = started + max_budget_sec

    used = used_urls if used_urls is not None else set()
    subject = (required_subject or (queries[0] if queries else "")).strip()
    space_mode = is_space_topic(f"{subject} {topic_context}")

    # Deduplicate and keep exact subject query FIRST
    ordered_queries: list[str] = []
    seen_q: set[str] = set()
    for raw_q in ([subject] + list(queries)):
        q = _clean_query(raw_q)
        if q and q.lower() not in seen_q:
            seen_q.add(q.lower())
            ordered_queries.append(q)

    verified_videos: list[dict[str, Any]] = []
    verified_images: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    rejected_count = 0
    reject_reasons: dict[str, int] = {}
    dl_errors: list[str] = []

    for q in ordered_queries[:3]:
        if time.monotonic() >= search_deadline:
            break
        try:
            found = search_open_visual_media(
                q,
                limit_per_bucket=6,
                pixabay_api_key=pixabay_api_key,
                pexels_api_key=pexels_api_key,
                space_mode=space_mode,
            )
        except Exception as exc:
            dl_errors.append(f"search:{str(exc)[:50]}")
            continue
        for item in found:
            url = item["url"]
            if url in used or url in seen_urls:
                continue
            seen_urls.add(url)
            ok, score, reason = score_media_relevance(
                item,
                required_subject=subject,
                alternate_names=alternate_names,
                must_match_terms=must_match_terms,
                forbidden_terms=forbidden_terms,
                topic_context=topic_context,
            )
            if not ok:
                rejected_count += 1
                key_reason = reason.split("(")[0].strip()
                reject_reasons[key_reason] = reject_reasons.get(key_reason, 0) + 1
                continue
            enriched = {**item, "relevance_score": score, "match_reason": reason}
            if item["media_type"] == "video":
                verified_videos.append(enriched)
            else:
                verified_images.append(enriched)

        # Early stop when we already have a strong exact-match video OR exact Wikipedia photo + another image
        if any(v["relevance_score"] >= 0.80 for v in verified_videos):
            break
        if any(im["source"] == "wikipedia" and im["relevance_score"] >= 0.80 for im in verified_images) and len(verified_images) >= 2 and q != ordered_queries[0]:
            break

    ranked = rank_visual_results_videos_first(verified_videos, space_mode=space_mode) + rank_visual_results_videos_first(
        verified_images, space_mode=space_mode
    )

    dl_attempts = 0
    max_dl_attempts = 5
    for item in ranked:
        if dl_attempts >= max_dl_attempts or time.monotonic() >= total_deadline:
            break
        url = item["url"]
        if url in used:
            continue
        candidate_urls = [url]
        fb_url = str(item.get("fallback_url") or "")
        if fb_url and fb_url not in candidate_urls and fb_url not in used:
            candidate_urls.append(fb_url)
        max_b = MAX_VIDEO_BYTES if item["media_type"] == "video" else MAX_IMAGE_BYTES
        for try_url in candidate_urls:
            if dl_attempts >= max_dl_attempts or time.monotonic() >= total_deadline:
                break
            dl_attempts += 1
            ext = Path(urlparse(try_url).path).suffix.lower()
            if item["media_type"] == "video":
                if ext not in (".mp4", ".webm", ".ogv", ".mov"):
                    ext = ".mp4"
            else:
                if ext not in (".jpg", ".jpeg", ".png", ".webp"):
                    ext = ".jpg"
            digest = hashlib.sha1(try_url.encode()).hexdigest()[:12]
            dest = out_dir / f"{item['source']}_{item['media_type']}_{digest}{ext}"
            try:
                _download_file(try_url, dest, max_bytes=max_b, deadline=total_deadline)
                if item["media_type"] == "video" and not _is_valid_video_file(dest):
                    dest.unlink(missing_ok=True)
                    raise RuntimeError("Invalid or unreadable video stream")
                used.add(url)
                used.add(try_url)
                return {
                    **item,
                    "url": try_url,
                    "path": str(dest),
                    "provider": item["source"],
                    "rejected_off_topic": rejected_count,
                }
            except Exception as exc:
                dl_errors.append(f"{item['source']}:{str(exc)[:60]}")

    # Last precision retry: direct exact Wikipedia lead photograph for alternate canonical names
    if subject and time.monotonic() < total_deadline:
        for wiki_q in list(dict.fromkeys([subject] + [a for a in (alternate_names or []) if a])):
            if time.monotonic() >= total_deadline:
                break
            for item in search_wikipedia_lead_image(wiki_q, limit=4):
                if time.monotonic() >= total_deadline:
                    break
                url = item["url"]
                if url in used:
                    continue
                ok, score, reason = score_media_relevance(
                    item,
                    required_subject=subject,
                    alternate_names=alternate_names,
                    forbidden_terms=forbidden_terms,
                    topic_context=topic_context,
                )
                if not ok:
                    rejected_count += 1
                    key_reason = reason.split("(")[0].strip()
                    reject_reasons[key_reason] = reject_reasons.get(key_reason, 0) + 1
                    continue
                candidate_urls = [url]
                fb_url = str(item.get("fallback_url") or "")
                if fb_url and fb_url not in candidate_urls and fb_url not in used:
                    candidate_urls.append(fb_url)
                for try_url in candidate_urls:
                    if time.monotonic() >= total_deadline:
                        break
                    ext = Path(urlparse(try_url).path).suffix.lower()
                    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
                        ext = ".jpg"
                    digest = hashlib.sha1(try_url.encode()).hexdigest()[:12]
                    dest = out_dir / f"wikipedia_image_{digest}{ext}"
                    try:
                        _download_file(try_url, dest, max_bytes=MAX_IMAGE_BYTES, deadline=total_deadline)
                        used.add(url)
                        used.add(try_url)
                        return {
                            **item,
                            "url": try_url,
                            "path": str(dest),
                            "provider": "wikipedia",
                            "relevance_score": score,
                            "match_reason": f"wiki lead retry: {reason}",
                            "rejected_off_topic": rejected_count,
                        }
                    except Exception as exc:
                        dl_errors.append(f"wiki_retry:{str(exc)[:60]}")

    elapsed = time.monotonic() - started
    top_reasons = sorted(reject_reasons.items(), key=lambda kv: -kv[1])[:3]
    print(
        f"    [media-diag] '{subject}' ({elapsed:.1f}s): candidates_seen={len(seen_urls)} "
        f"verified_vid={len(verified_videos)} verified_img={len(verified_images)} "
        f"rejected={rejected_count} top_reject={top_reasons} dl_errors={dl_errors[:3]}",
        flush=True,
    )
    return None


def _synthesize_fallback_sfx(tag: str, out_wav: Path) -> Path:
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    kind = (tag or "whoosh").lower()
    if "boom" in kind or "impact" in kind or "thud" in kind:
        src = "sine=frequency=90:duration=0.65,afade=t=out:st=0.1:d=0.55,volume=0.55"
    elif "chime" in kind or "bell" in kind or "ding" in kind:
        src = "sine=frequency=880:duration=0.55,afade=t=out:st=0.05:d=0.5,volume=0.32"
    elif "tick" in kind or "click" in kind:
        src = "sine=frequency=1200:duration=0.08,afade=t=out:st=0.02:d=0.06,volume=0.35"
    else:
        src = "anoisesrc=color=pink:duration=0.5:amplitude=0.25,bandpass=f=700:width_type=h:w=500,afade=t=in:d=0.12,afade=t=out:st=0.22:d=0.28"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", src, "-ar", "48000", "-ac", "2", str(out_wav)],
        check=True,
    )
    return out_wav


def fetch_best_sfx(
    tag: str,
    out_dir: Path,
    freesound_api_key: str = "",
) -> dict[str, Any]:
    """Download a short SFX clip from Wikimedia Commons (or Freesound), falling back to FFmpeg WAV."""
    clean_tag = _clean_query(tag) or "whoosh"
    items = search_open_sfx(clean_tag, freesound_api_key=freesound_api_key, limit=4)
    for item in items:
        url = item["url"]
        ext = Path(urlparse(url).path).suffix.lower() or ".ogg"
        digest = hashlib.sha1(url.encode()).hexdigest()[:10]
        dest = out_dir / f"sfx_{item['source']}_{digest}{ext}"
        try:
            _download_file(url, dest, max_bytes=MAX_AUDIO_BYTES)
            return {**item, "path": str(dest)}
        except Exception:
            continue

    wav = out_dir / f"sfx_synth_{re.sub(r'[^a-z0-9]+', '_', clean_tag.lower())}.wav"
    _synthesize_fallback_sfx(clean_tag, wav)
    return {
        "id": f"synth:{clean_tag}",
        "title": f"Synthesized {clean_tag}",
        "source": "synth",
        "media_type": "audio",
        "url": "",
        "license": "Generated locally (FFmpeg)",
        "duration_sec": 0.5,
        "path": str(wav),
    }


def _main() -> None:
    parser = argparse.ArgumentParser(description="Fetch exact-match videos first, then verified images and SFX.")
    parser.add_argument("--query", required=True, help="Visual search query")
    parser.add_argument("--subject", default="", help="Exact subject name required to match metadata")
    parser.add_argument("--sfx", default="", help="Optional SFX query (e.g., whoosh, rocket launch, thunder)")
    parser.add_argument("--out", default="output/open_media", help="Output folder")
    parser.add_argument("--search-only", action="store_true", help="Print JSON results without downloading")
    args = parser.parse_args()

    out_dir = Path(args.out)
    if args.search_only:
        payload: dict[str, Any] = {"visual": search_open_visual_media(args.query)}
        if args.sfx:
            payload["sfx"] = search_open_sfx(args.sfx, freesound_api_key=os.getenv("FREESOUND_API_KEY", ""))
        print(json.dumps(payload, indent=2))
        return

    report: dict[str, Any] = {
        "visual": fetch_best_visual_media([args.query], out_dir, required_subject=args.subject or args.query)
    }
    if args.sfx:
        report["sfx"] = fetch_best_sfx(args.sfx, out_dir, freesound_api_key=os.getenv("FREESOUND_API_KEY", ""))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    _main()
