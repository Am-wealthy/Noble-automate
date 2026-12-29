export type OpenMediaSource = 'nasa' | 'wikimedia' | 'pixabay' | 'pexels' | 'freesound';
export type OpenMediaType = 'video' | 'image' | 'audio';

export interface OpenMediaItem {
  id: string;
  title: string;
  description: string;
  source: OpenMediaSource;
  mediaType: OpenMediaType;
  url: string;
  thumbnailUrl: string;
  license: string;
  durationSec?: number;
  width?: number;
  height?: number;
}

const ALLOWED_HOST_SUFFIXES = [
  'nasa.gov',
  'wikimedia.org',
  'wikipedia.org',
  'pixabay.com',
  'cdn.pixabay.com',
  'pexels.com',
  'api.pexels.com',
  'videos.pexels.com',
  'images.pexels.com',
  'freesound.org',
  'cdn.freesound.org',
];

export function normalizeOpenMediaUrl(rawUrl: string): string {
  const trimmed = String(rawUrl || '').trim();
  if (!trimmed) return '';
  try {
    const parsed = new URL(trimmed);
    const host = parsed.hostname.toLowerCase();
    const allowed = ALLOWED_HOST_SUFFIXES.some((s) => host === s || host.endsWith(`.${s}`));
    if (!allowed) return '';
    if (parsed.protocol === 'http:') {
      parsed.protocol = 'https:';
    }
    return parsed.protocol === 'https:' ? parsed.toString() : '';
  } catch {
    return '';
  }
}

export function isSafeOpenMediaUrl(rawUrl: string): boolean {
  try {
    const parsed = new URL(String(rawUrl || '').trim());
    if (parsed.protocol !== 'https:' || !parsed.hostname) {
      return false;
    }
    const host = parsed.hostname.toLowerCase();
    return ALLOWED_HOST_SUFFIXES.some((s) => host === s || host.endsWith(`.${s}`));
  } catch {
    return false;
  }
}

export function cleanOpenMediaQuery(query: string): string {
  return String(query || '')
    .replace(/[^\w\s\-']/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 120);
}

/**
 * Enforces strict ALL-videos-first priority:
 * 1. NASA videos
 * 2. Wikimedia Commons videos
 * 3. Pixabay HD videos
 * 4. Pexels HD videos
 * 5. NASA high-res images
 * 6. Wikimedia Commons high-res images
 * 7. Pixabay images / 3D renders
 * 8. Pexels high-res photos
 * (Audio / SFX sorted after visuals when mixed.)
 */
export function rankOpenMediaVideosFirst(items: OpenMediaItem[]): OpenMediaItem[] {
  const rankOf = (item: OpenMediaItem): number => {
    if (item.source === 'nasa' && item.mediaType === 'video') return 0;
    if (item.source === 'wikimedia' && item.mediaType === 'video') return 1;
    if (item.source === 'pixabay' && item.mediaType === 'video') return 2;
    if (item.source === 'pexels' && item.mediaType === 'video') return 3;
    if (item.source === 'nasa' && item.mediaType === 'image') return 4;
    if (item.source === 'wikimedia' && item.mediaType === 'image') return 5;
    if (item.source === 'pixabay' && item.mediaType === 'image') return 6;
    if (item.source === 'pexels' && item.mediaType === 'image') return 7;
    if (item.source === 'wikimedia' && item.mediaType === 'audio') return 8;
    if (item.source === 'nasa' && item.mediaType === 'audio') return 9;
    if (item.source === 'freesound' && item.mediaType === 'audio') return 10;
    return 11;
  };
  const seen = new Set<string>();
  const deduped: OpenMediaItem[] = [];
  for (const item of items) {
    if (!item?.url || seen.has(item.url) || !isSafeOpenMediaUrl(item.url)) {
      continue;
    }
    seen.add(item.url);
    deduped.push(item);
  }
  return deduped.sort((a, b) => {
    const rankDiff = rankOf(a) - rankOf(b);
    if (rankDiff !== 0) return rankDiff;
    const areaA = (a.width || 0) * (a.height || 0);
    const areaB = (b.width || 0) * (b.height || 0);
    return areaB - areaA;
  });
}

export function pickBestNasaVideoUrl(manifestUrls: string[]): string {
  const mp4s = manifestUrls
    .map((u) => (typeof u === 'string' ? normalizeOpenMediaUrl(u) : ''))
    .filter((u) => u.toLowerCase().endsWith('.mp4'));
  if (mp4s.length === 0) return '';
  for (const preferred of ['~large.mp4', '~medium.mp4', '~orig.mp4', '~small.mp4', '~mobile.mp4', '~preview.mp4']) {
    const match = mp4s.find((u) => u.toLowerCase().includes(preferred));
    if (match) return match;
  }
  return mp4s[0];
}

export function pickBestNasaImageUrl(manifestUrls: string[], fallbackThumb = ''): string {
  const imgs = manifestUrls
    .map((u) => (typeof u === 'string' ? normalizeOpenMediaUrl(u) : ''))
    .filter((u) => /\.(jpe?g|png)$/i.test(u));
  for (const preferred of ['~large.', '~orig.', '~medium.']) {
    const match = imgs.find((u) => u.toLowerCase().includes(preferred));
    if (match) return match;
  }
  if (imgs.length > 0) return imgs[0];
  return normalizeOpenMediaUrl(fallbackThumb);
}

export function pickBestPixabayVideoUrl(videos?: Record<string, { url?: string }>): string {
  if (!videos || typeof videos !== 'object') return '';
  for (const tier of ['large', 'medium', 'small', 'tiny']) {
    const candidate = normalizeOpenMediaUrl(videos[tier]?.url || '');
    if (candidate) return candidate;
  }
  return '';
}

export function stripHtmlTags(raw: string): string {
  return String(raw || '')
    .replace(/<[^>]+>/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}
