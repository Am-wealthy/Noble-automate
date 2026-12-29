#!/usr/bin/env python3
"""Open Media Fetcher — High-Quality Videos First (NASA, Wikimedia, Pixabay, Pexels) + Wikimedia SFX.

Priority order for visual scenes (ALL video sources checked before ANY image fallback):
  1. NASA HD videos (`images-api.nasa.gov/search?media_type=video` -> MP4)
  2. Wikimedia Commons videos (`commons.wikimedia.org/w/api.php`, `filetype:video`)
  3. Pixabay HD videos (`PIXABAY_API_KEY`)
  4. Pexels HD videos (`PEXELS_API_KEY`)
  5. NASA high-res images
  6. Wikimedia Commons high-res images (`width >= 1080` preferred)
  7. Pixabay high-res images / 3D renders
  8. Pexels high-res photos

Priority order for sound effects (SFX):
  1. Wikimedia Commons short audio clips (`filetype:audio`, duration <= 15s)
  2. NASA audio clips (`media_type=audio`)
  3. Optional Freesound API preview MP3 (`FREESOUND_API_KEY`)
  4. Local FFmpeg-synthesized WAV fallback (whoosh/impact/chime/tick/rumble)

CLI test usage:
    python pipelines/open_media_fetcher.py --query "snow leopard" --sfx "whoosh" --out output/open_media
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

NASA_SEARCH_URL = "https://images-api.nasa.gov/search"
WIKIMEDIA_API_URL = "https://commons.wikimedia.org/w/api.php"
PIXABAY_VIDEO_URL = "https://pixabay.com/api/videos/"
PIXABAY_IMAGE_URL = "https://pixabay.com/api/"
PEXELS_VIDEO_URL = "https://api.pexels.com/videos/search"
PEXELS_IMAGE_URL = "https://api.pexels.com/v1/search"
FREESOUND_SEARCH_URL = "https://freesound.org/apiv2/search/text/"

USER_AGENT = "DocuStreamStudio/1.0 (https://github.com/docustream-studio; open-media-fetcher)"
REQUEST_TIMEOUT_SEC = 18
MAX_VIDEO_BYTES = 120 * 1024 * 1024
MAX_IMAGE_BYTES = 25 * 1024 * 1024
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


def search_nasa_media(query: str, media_type: str, limit: int = 6) -> list[dict[str, Any]]:
    """Search NASA Image and Video Library ('video', 'image', or 'audio'). No API key required."""
    q = _clean_query(query)
    if not q or media_type not in ("video", "image", "audio"):
        return []
    try:
        payload = _http_get_json(
            NASA_SEARCH_URL,
            params={"q": q, "media_type": media_type, "page_size": max(1, min(12, limit))},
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
        desc = re.sub(r"\s+", " ", str(meta.get("description") or "")).strip()[:220]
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
                "title": title or q,
                "description": desc,
                "source": "nasa",
                "media_type": media_type,
                "url": download_url,
                "thumbnail_url": thumb or (download_url if media_type == "image" else ""),
                "license": "Public Domain (NASA)",
                "duration_sec": 0.0,
            }
        )
    return results


def search_wikimedia_media(query: str, media_type: str, limit: int = 6) -> list[dict[str, Any]]:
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
                "gsrlimit": max(1, min(15, limit * 2)),
                "gsrsearch": gsrsearch,
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata|duration",
                "iiurlwidth": "1600",
            },
        )
    except Exception:
        return []

    pages = list(((payload.get("query") or {}).get("pages") or {}).values())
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
            if not (mime in ("image/jpeg", "image/png", "image/webp")):
                continue
            w = int(info.get("width") or 0)
            if w and w < 640:
                continue
            if size > MAX_IMAGE_BYTES:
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
        desc = re.sub(r"\s+", " ", desc).strip()[:220]
        thumb = str(info.get("thumburl") or (url if media_type == "image" else "")).strip()
        if thumb and not _is_safe_https_url(thumb):
            thumb = ""

        results.append(
            {
                "id": f"wikimedia:{page.get('pageid') or hashlib.sha1(url.encode()).hexdigest()[:10]}",
                "title": str(page.get("title") or "").replace("File:", "").strip() or q,
                "description": desc,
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
    limit: int = 6,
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
        params["image_type"] = "all"  # includes photos + 3D illustrations/renders

    try:
        payload = _http_get_json(endpoint, params=params)
    except Exception:
        return []

    hits = (payload.get("hits") or [])[:limit]
    results: list[dict[str, Any]] = []
    for hit in hits:
        tags = str(hit.get("tags") or q).strip()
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
                "title": tags or q,
                "description": tags,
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
    limit: int = 6,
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
            # Prefer Full HD (1080-1920px wide) without pulling massive raw 4K files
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
            thumb = _normalize_open_media_url(str(vid.get("image") or ""))
            results.append(
                {
                    "id": f"pexels:{vid.get('id') or hashlib.sha1(url.encode()).hexdigest()[:10]}",
                    "title": f"{q} ({vid.get('id')})",
                    "description": str(vid.get("url") or "").strip(),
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
            thumb = _normalize_open_media_url(str(src.get("large") or src.get("medium") or url))
            alt = str(photo.get("alt") or q).strip()
            results.append(
                {
                    "id": f"pexels:{photo.get('id') or hashlib.sha1(url.encode()).hexdigest()[:10]}",
                    "title": alt or q,
                    "description": alt,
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


def rank_visual_results_videos_first(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enforce ALL videos first (NASA -> Wikimedia -> Pixabay -> Pexels), then high-res images."""
    order = {
        ("nasa", "video"): 0,
        ("wikimedia", "video"): 1,
        ("pixabay", "video"): 2,
        ("pexels", "video"): 3,
        ("nasa", "image"): 4,
        ("wikimedia", "image"): 5,
        ("pixabay", "image"): 6,
        ("pexels", "image"): 7,
    }
    return sorted(
        items,
        key=lambda x: (
            order.get((x.get("source", ""), x.get("media_type", "")), 9),
            -(int(x.get("width") or 0) * int(x.get("height") or 0)),
        ),
    )


def search_open_visual_media(
    query: str,
    limit_per_bucket: int = 4,
    pixabay_api_key: str = "",
    pexels_api_key: str = "",
) -> list[dict[str, Any]]:
    """Fetch NASA, Wikimedia, Pixabay & Pexels media ordered ALL VIDEOS FIRST, then high-res images."""
    pixa_key = (pixabay_api_key or os.getenv("PIXABAY_API_KEY", "")).strip()
    pex_key = (pexels_api_key or os.getenv("PEXELS_API_KEY", "")).strip()

    nasa_videos = search_nasa_media(query, "video", limit=limit_per_bucket)
    wiki_videos = search_wikimedia_media(query, "video", limit=limit_per_bucket)
    pixabay_videos = search_pixabay_media(query, "video", pixa_key, limit=limit_per_bucket) if pixa_key else []
    pexels_videos = search_pexels_media(query, "video", pex_key, limit=limit_per_bucket) if pex_key else []

    nasa_images = search_nasa_media(query, "image", limit=limit_per_bucket)
    wiki_images = search_wikimedia_media(query, "image", limit=limit_per_bucket)
    pixabay_images = search_pixabay_media(query, "image", pixa_key, limit=limit_per_bucket) if pixa_key else []
    pexels_images = search_pexels_media(query, "image", pex_key, limit=limit_per_bucket) if pex_key else []

    return rank_visual_results_videos_first(
        nasa_videos
        + wiki_videos
        + pixabay_videos
        + pexels_videos
        + nasa_images
        + wiki_images
        + pixabay_images
        + pexels_images
    )


def search_open_sfx(query: str, freesound_api_key: str = "", limit: int = 6) -> list[dict[str, Any]]:
    """Fetch short SFX clips from Wikimedia Commons first, then NASA audio and optional Freesound."""
    items = search_wikimedia_media(query, "audio", limit=limit)
    if len(items) < limit:
        items.extend(search_nasa_media(query, "audio", limit=limit - len(items)))
    if len(items) < limit and freesound_api_key:
        items.extend(search_freesound_sfx(query, freesound_api_key, limit=limit - len(items)))
    return items


def _download_file(url: str, dest: Path, max_bytes: int) -> Path:
    if not _is_safe_https_url(url):
        raise ValueError(f"Blocked unsafe download URL: {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=30) as resp:
        total = 0
        with open(dest, "wb") as fh:
            while True:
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


def fetch_best_visual_media(
    queries: list[str],
    out_dir: Path,
    used_urls: set[str] | None = None,
    pixabay_api_key: str = "",
    pexels_api_key: str = "",
) -> dict[str, Any] | None:
    """Download highest-quality visual: ALL videos first (NASA/Wikimedia/Pixabay/Pexels), then high-res images."""
    used = used_urls if used_urls is not None else set()
    candidates: list[dict[str, Any]] = []
    for raw_q in queries:
        q = _clean_query(raw_q)
        if not q:
            continue
        found = search_open_visual_media(
            q,
            limit_per_bucket=4,
            pixabay_api_key=pixabay_api_key,
            pexels_api_key=pexels_api_key,
        )
        for item in found:
            if item["url"] not in used:
                candidates.append(item)
        if any(c["media_type"] == "video" for c in candidates):
            break

    for item in rank_visual_results_videos_first(candidates):
        url = item["url"]
        if url in used:
            continue
        ext = Path(urlparse(url).path).suffix.lower()
        if item["media_type"] == "video":
            if ext not in (".mp4", ".webm", ".ogv", ".mov"):
                ext = ".mp4"
            max_b = MAX_VIDEO_BYTES
        else:
            if ext not in (".jpg", ".jpeg", ".png", ".webp"):
                ext = ".jpg"
            max_b = MAX_IMAGE_BYTES
        digest = hashlib.sha1(url.encode()).hexdigest()[:12]
        dest = out_dir / f"{item['source']}_{item['media_type']}_{digest}{ext}"
        try:
            _download_file(url, dest, max_bytes=max_b)
            used.add(url)
            return {
                **item,
                "path": str(dest),
                "provider": item["source"],
                "relevance_score": 9.5 if item["media_type"] == "video" else 7.5,
            }
        except Exception:
            continue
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
    parser = argparse.ArgumentParser(description="Fetch Wikimedia & NASA media (videos first) and SFX.")
    parser.add_argument("--query", required=True, help="Visual search query")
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

    report: dict[str, Any] = {"visual": fetch_best_visual_media([args.query], out_dir)}
    if args.sfx:
        report["sfx"] = fetch_best_sfx(args.sfx, out_dir, freesound_api_key=os.getenv("FREESOUND_API_KEY", ""))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    _main()
