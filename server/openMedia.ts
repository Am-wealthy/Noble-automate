import {
  cleanOpenMediaQuery,
  isSafeOpenMediaUrl,
  normalizeOpenMediaUrl,
  pickBestNasaImageUrl,
  pickBestNasaVideoUrl,
  pickBestPixabayVideoUrl,
  rankOpenMediaVideosFirst,
  stripHtmlTags,
  type OpenMediaItem,
} from '../src/utils/openMedia.ts';

const NASA_SEARCH_URL = 'https://images-api.nasa.gov/search';
const WIKIMEDIA_API_URL = 'https://commons.wikimedia.org/w/api.php';
const PIXABAY_VIDEO_URL = 'https://pixabay.com/api/videos/';
const PIXABAY_IMAGE_URL = 'https://pixabay.com/api/';
const FREESOUND_SEARCH_URL = 'https://freesound.org/apiv2/search/text/';
const USER_AGENT = 'DocuStreamStudio/1.0 (https://github.com/docustream-studio; open-media-search)';
const MAX_SFX_DURATION_SEC = 15;

async function fetchJsonWithTimeout(url: string, timeoutMs = 12_000): Promise<unknown> {
  if (!isSafeOpenMediaUrl(url)) {
    throw new Error('Blocked unsafe upstream URL');
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const resp = await fetch(url, {
      headers: {
        'User-Agent': USER_AGENT,
        Accept: 'application/json',
      },
      signal: controller.signal,
    });
    if (!resp.ok) {
      throw new Error(`Upstream HTTP ${resp.status}`);
    }
    return await resp.json();
  } finally {
    clearTimeout(timer);
  }
}

interface NasaCollectionPayload {
  collection?: {
    items?: Array<{
      href?: string;
      data?: Array<{
        nasa_id?: string;
        title?: string;
        description?: string;
      }>;
      links?: Array<{
        href?: string;
        render?: string;
      }>;
    }>;
  };
}

async function searchNasaMedia(
  query: string,
  mediaType: 'video' | 'image' | 'audio',
  limit = 4
): Promise<OpenMediaItem[]> {
  const url = `${NASA_SEARCH_URL}?q=${encodeURIComponent(query)}&media_type=${mediaType}&page_size=${limit}`;
  try {
    const payload = (await fetchJsonWithTimeout(url)) as NasaCollectionPayload;
    const rawItems = (payload.collection?.items ?? []).slice(0, limit);
    const resolved = await Promise.all(
      rawItems.map(async (item): Promise<OpenMediaItem | null> => {
        const meta = item.data?.[0];
        if (!meta) return null;
        const thumb = normalizeOpenMediaUrl(
          item.links?.find((l) => l.render === 'image' && normalizeOpenMediaUrl(l.href || ''))?.href || ''
        );
        let assetUrl = '';
        const manifestHref = normalizeOpenMediaUrl(item.href || '');
        if (manifestHref) {
          try {
            const manifest = await fetchJsonWithTimeout(manifestHref, 8_000);
            if (Array.isArray(manifest)) {
              const normalizedList = (manifest as string[])
                .map((u) => (typeof u === 'string' ? normalizeOpenMediaUrl(u) : ''))
                .filter(Boolean);
              if (mediaType === 'video') {
                assetUrl = pickBestNasaVideoUrl(normalizedList);
              } else if (mediaType === 'image') {
                assetUrl = pickBestNasaImageUrl(normalizedList, thumb);
              } else {
                assetUrl =
                  normalizedList.find((u) => /\.(mp3|wav|ogg|m4a)$/i.test(u)) || '';
              }
            }
          } catch {
            assetUrl = mediaType === 'image' ? thumb : '';
          }
        } else if (mediaType === 'image') {
          assetUrl = thumb;
        }
        if (!assetUrl || !isSafeOpenMediaUrl(assetUrl)) return null;
        return {
          id: `nasa:${meta.nasa_id || assetUrl.slice(-16)}`,
          title: String(meta.title || query).trim(),
          description: stripHtmlTags(meta.description || '').slice(0, 200),
          source: 'nasa',
          mediaType,
          url: assetUrl,
          thumbnailUrl: thumb || (mediaType === 'image' ? assetUrl : ''),
          license: 'Public Domain (NASA)',
        };
      })
    );
    return resolved.filter((x): x is OpenMediaItem => x !== null);
  } catch {
    return [];
  }
}

interface WikimediaPayload {
  query?: {
    pages?: Record<
      string,
      {
        pageid?: number;
        title?: string;
        imageinfo?: Array<{
          url?: string;
          thumburl?: string;
          mime?: string;
          size?: number;
          width?: number;
          height?: number;
          duration?: number;
          extmetadata?: {
            LicenseShortName?: { value?: string };
            ImageDescription?: { value?: string };
          };
        }>;
      }
    >;
  };
}

async function searchWikimediaMedia(
  query: string,
  mediaType: 'video' | 'image' | 'audio',
  limit = 4
): Promise<OpenMediaItem[]> {
  const filetype =
    mediaType === 'video'
      ? 'filetype:video'
      : mediaType === 'image'
        ? 'filetype:bitmap'
        : 'filetype:audio';
  const sfxHint =
    mediaType === 'audio' && !/\b(sound|sfx|audio|effect)\b/i.test(query) ? ' sound effect' : '';
  const gsrsearch = `${query}${sfxHint} ${filetype}`;

  const params = new URLSearchParams({
    action: 'query',
    format: 'json',
    generator: 'search',
    gsrnamespace: '6',
    gsrlimit: String(Math.min(16, limit * 3)),
    gsrsearch,
    prop: 'imageinfo',
    iiprop: 'url|size|mime|extmetadata|duration',
    iiurlwidth: '800',
  });

  try {
    const payload = (await fetchJsonWithTimeout(`${WIKIMEDIA_API_URL}?${params.toString()}`)) as WikimediaPayload;
    const pages = Object.values(payload.query?.pages ?? {});
    const out: OpenMediaItem[] = [];
    for (const page of pages) {
      const info = page.imageinfo?.[0];
      if (!info?.url || !isSafeOpenMediaUrl(info.url)) continue;
      const mime = String(info.mime || '').toLowerCase();
      const duration = Number(info.duration || 0);
      const width = Number(info.width || 0);
      const height = Number(info.height || 0);

      if (mediaType === 'video') {
        if (!mime.startsWith('video/') && !/\.(mp4|webm|ogv)$/i.test(info.url)) continue;
      } else if (mediaType === 'image') {
        if (!['image/jpeg', 'image/png', 'image/webp'].includes(mime)) continue;
        if (width > 0 && width < 640) continue;
      } else if (mediaType === 'audio') {
        if (!mime.startsWith('audio/') && !/\.(ogg|wav|mp3|flac)$/i.test(info.url)) continue;
        if (duration > MAX_SFX_DURATION_SEC) continue;
      }

      const thumb =
        info.thumburl && isSafeOpenMediaUrl(info.thumburl)
          ? info.thumburl
          : mediaType === 'image'
            ? info.url
            : '';

      out.push({
        id: `wikimedia:${page.pageid || info.url.slice(-16)}`,
        title: String(page.title || query).replace(/^File:/i, '').trim(),
        description: stripHtmlTags(info.extmetadata?.ImageDescription?.value || '').slice(0, 200),
        source: 'wikimedia',
        mediaType,
        url: info.url,
        thumbnailUrl: thumb,
        license: stripHtmlTags(info.extmetadata?.LicenseShortName?.value || 'Wikimedia Commons'),
        ...(duration > 0 ? { durationSec: Math.round(duration * 100) / 100 } : {}),
        ...(width > 0 ? { width } : {}),
        ...(height > 0 ? { height } : {}),
      });
      if (out.length >= limit) break;
    }
    return out;
  } catch {
    return [];
  }
}

interface FreesoundPayload {
  results?: Array<{
    id?: number;
    name?: string;
    description?: string;
    license?: string;
    duration?: number;
    previews?: {
      'preview-hq-mp3'?: string;
      'preview-lq-mp3'?: string;
    };
  }>;
}

async function searchFreesoundSfx(query: string, limit = 4): Promise<OpenMediaItem[]> {
  const token = (process.env.FREESOUND_API_KEY || '').trim();
  if (!token) return [];
  const params = new URLSearchParams({
    query,
    filter: `duration:[0.2 TO ${MAX_SFX_DURATION_SEC}]`,
    fields: 'id,name,previews,license,duration,description',
    page_size: String(limit),
    token,
  });
  try {
    const payload = (await fetchJsonWithTimeout(`${FREESOUND_SEARCH_URL}?${params.toString()}`)) as FreesoundPayload;
    return (payload.results ?? [])
      .map((item): OpenMediaItem | null => {
        const url = item.previews?.['preview-hq-mp3'] || item.previews?.['preview-lq-mp3'] || '';
        if (!url || !isSafeOpenMediaUrl(url)) return null;
        return {
          id: `freesound:${item.id}`,
          title: String(item.name || query).trim(),
          description: stripHtmlTags(item.description || '').slice(0, 200),
          source: 'freesound',
          mediaType: 'audio',
          url,
          thumbnailUrl: '',
          license: String(item.license || 'Freesound'),
          durationSec: Math.round(Number(item.duration || 0) * 100) / 100,
        };
      })
      .filter((x): x is OpenMediaItem => x !== null);
  } catch {
    return [];
  }
}

interface PixabayPayload {
  hits?: Array<{
    id?: number;
    tags?: string;
    duration?: number;
    largeImageURL?: string;
    webformatURL?: string;
    videos?: Record<string, { url?: string; thumbnail?: string }>;
  }>;
}

async function searchPixabayMedia(
  query: string,
  mediaType: 'video' | 'image',
  limit = 4
): Promise<OpenMediaItem[]> {
  const key = (process.env.PIXABAY_API_KEY || '').trim();
  if (!key) return [];
  const params = new URLSearchParams({
    key,
    q: query,
    per_page: String(Math.max(3, Math.min(20, limit))),
    safesearch: 'true',
  });
  const endpoint = mediaType === 'video' ? PIXABAY_VIDEO_URL : PIXABAY_IMAGE_URL;
  if (mediaType === 'image') {
    params.set('image_type', 'all'); // photos + 3D illustrations/renders
  }
  try {
    const payload = (await fetchJsonWithTimeout(`${endpoint}?${params.toString()}`)) as PixabayPayload;
    return (payload.hits ?? [])
      .slice(0, limit)
      .map((hit): OpenMediaItem | null => {
        const title = String(hit.tags || query).trim();
        if (mediaType === 'video') {
          const url = pickBestPixabayVideoUrl(hit.videos);
          const thumb = normalizeOpenMediaUrl(
            hit.videos?.medium?.thumbnail || hit.videos?.small?.thumbnail || ''
          );
          if (!url) return null;
          return {
            id: `pixabay:${hit.id || url.slice(-16)}`,
            title,
            description: title,
            source: 'pixabay',
            mediaType: 'video',
            url,
            thumbnailUrl: thumb,
            license: 'Pixabay License',
            ...(hit.duration ? { durationSec: Math.round(hit.duration * 100) / 100 } : {}),
          };
        }
        const url = normalizeOpenMediaUrl(hit.largeImageURL || hit.webformatURL || '');
        const thumb = normalizeOpenMediaUrl(hit.webformatURL || url);
        if (!url) return null;
        return {
          id: `pixabay:${hit.id || url.slice(-16)}`,
          title,
          description: title,
          source: 'pixabay',
          mediaType: 'image',
          url,
          thumbnailUrl: thumb,
          license: 'Pixabay License',
        };
      })
      .filter((x): x is OpenMediaItem => x !== null);
  } catch {
    return [];
  }
}

export async function searchOpenMedia(input: {
  query: string;
  kind: 'visual' | 'sfx' | 'all';
}): Promise<{ query: string; kind: 'visual' | 'sfx' | 'all'; items: OpenMediaItem[] }> {
  const query = cleanOpenMediaQuery(input.query);
  if (!query) {
    return { query: '', kind: input.kind, items: [] };
  }

  if (input.kind === 'sfx') {
    const [wikiAudio, nasaAudio, freesoundAudio] = await Promise.all([
      searchWikimediaMedia(query, 'audio', 6),
      searchNasaMedia(query, 'audio', 4),
      searchFreesoundSfx(query, 4),
    ]);
    return {
      query,
      kind: 'sfx',
      items: rankOpenMediaVideosFirst([...wikiAudio, ...nasaAudio, ...freesoundAudio]),
    };
  }

  const [nasaVideos, wikiVideos, pixabayVideos, nasaImages, wikiImages, pixabayImages, wikiAudio] =
    await Promise.all([
      searchNasaMedia(query, 'video', 4),
      searchWikimediaMedia(query, 'video', 4),
      searchPixabayMedia(query, 'video', 4),
      searchNasaMedia(query, 'image', 4),
      searchWikimediaMedia(query, 'image', 4),
      searchPixabayMedia(query, 'image', 4),
      input.kind === 'all' ? searchWikimediaMedia(query, 'audio', 4) : Promise.resolve([]),
    ]);

  return {
    query,
    kind: input.kind,
    items: rankOpenMediaVideosFirst([
      ...nasaVideos,
      ...wikiVideos,
      ...pixabayVideos,
      ...nasaImages,
      ...wikiImages,
      ...pixabayImages,
      ...wikiAudio,
    ]),
  };
}
