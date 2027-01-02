import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT_DIR = path.resolve(__dirname, '..');
const THUMBNAILS_DIR = path.resolve(ROOT_DIR, 'public', 'assets', 'thumbnails');

const POLLINATIONS_EDITS_URL = 'https://gen.pollinations.ai/v1/images/edits';
const MAX_PROMPT_LENGTH = 1000;
const MAX_IMAGE_BYTES = 8 * 1024 * 1024;
const REQUEST_TIMEOUT_MS = 90_000;

export const ALLOWED_POLLINATIONS_MODELS = [
  'kontext',
  'nanobanana',
  'nanobanana-pro',
  'gptimage',
  'gptimage-large',
  'black-forest-labs/flux.1-kontext-pro',
] as const;

export type PollinationsEditModel = (typeof ALLOWED_POLLINATIONS_MODELS)[number];

const ALLOWED_THUMB_EXTS = new Set(['.jpg', '.jpeg', '.png', '.webp']);

export interface PollinationsEditInput {
  prompt: string;
  model?: string;
  thumbnailName?: string;
  imageBase64?: string;
  seed?: number;
  strictPreserve?: boolean;
}

export interface PollinationsEditResult {
  model: PollinationsEditModel;
  prompt: string;
  appliedPrompt: string;
  mimeType: 'image/png' | 'image/jpeg' | 'image/webp';
  dataUrl: string;
  bytes: number;
  elapsedMs: number;
}

export interface SavedThumbnailItem {
  name: string;
  url: string;
  bytes: number;
}

export class PollinationsError extends Error {
  status: number;
  constructor(message: string, status = 500) {
    super(message);
    this.name = 'PollinationsError';
    this.status = status;
  }
}

export function isPollinationsConfigured(): boolean {
  return Boolean((process.env.POLLINATIONS_API_KEY || '').trim());
}

function getApiKey(): string {
  const key = (process.env.POLLINATIONS_API_KEY || '').trim();
  if (!key) {
    throw new PollinationsError(
      'POLLINATIONS_API_KEY is not configured on the server. Add it to your environment secrets and restart.',
      503,
    );
  }
  return key;
}

function detectImageMime(bytes: Uint8Array): 'image/png' | 'image/jpeg' | 'image/webp' | null {
  if (bytes.byteLength < 12) return null;
  if (
    bytes[0] === 0x89 &&
    bytes[1] === 0x50 &&
    bytes[2] === 0x4e &&
    bytes[3] === 0x47
  ) {
    return 'image/png';
  }
  if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
    return 'image/jpeg';
  }
  if (
    bytes[0] === 0x52 &&
    bytes[1] === 0x49 &&
    bytes[2] === 0x46 &&
    bytes[3] === 0x46 &&
    bytes[8] === 0x57 &&
    bytes[9] === 0x45 &&
    bytes[10] === 0x42 &&
    bytes[11] === 0x50
  ) {
    return 'image/webp';
  }
  return null;
}

function mimeToExt(mime: 'image/png' | 'image/jpeg' | 'image/webp'): string {
  if (mime === 'image/png') return '.png';
  if (mime === 'image/webp') return '.webp';
  return '.jpeg';
}

function resolveInsideThumbnails(filename: string): string {
  const base = path.basename(filename.trim());
  if (!base || base !== filename.trim() || base.startsWith('.')) {
    throw new PollinationsError('Invalid thumbnail filename.', 400);
  }
  const ext = path.extname(base).toLowerCase();
  if (!ALLOWED_THUMB_EXTS.has(ext)) {
    throw new PollinationsError('Only PNG, JPEG, or WEBP thumbnails are supported.', 400);
  }
  const resolved = path.resolve(THUMBNAILS_DIR, base);
  if (!resolved.startsWith(THUMBNAILS_DIR + path.sep)) {
    throw new PollinationsError('Invalid thumbnail path.', 400);
  }
  return resolved;
}

export function listSavedThumbnails(): SavedThumbnailItem[] {
  if (!fs.existsSync(THUMBNAILS_DIR)) return [];
  const entries = fs.readdirSync(THUMBNAILS_DIR, { withFileTypes: true });
  return entries
    .filter((d) => d.isFile() && !d.name.startsWith('.') && ALLOWED_THUMB_EXTS.has(path.extname(d.name).toLowerCase()))
    .map((d) => {
      const fullPath = resolveInsideThumbnails(d.name);
      const stat = fs.statSync(fullPath);
      return {
        name: d.name,
        url: `/assets/thumbnails/${encodeURIComponent(d.name)}`,
        bytes: stat.size,
      };
    })
    .sort((a, b) => a.name.localeCompare(b.name));
}

function decodeBase64Image(rawInput: string): { bytes: Buffer; mime: 'image/png' | 'image/jpeg' | 'image/webp' } {
  const trimmed = rawInput.trim();
  const commaIdx = trimmed.startsWith('data:') ? trimmed.indexOf(',') : -1;
  const b64 = commaIdx >= 0 ? trimmed.slice(commaIdx + 1) : trimmed;
  if (!b64 || !/^[A-Za-z0-9+/=\s]+$/.test(b64)) {
    throw new PollinationsError('Image data must be a valid base64-encoded PNG, JPEG, or WEBP.', 400);
  }
  const bytes = Buffer.from(b64.replace(/\s+/g, ''), 'base64');
  if (bytes.byteLength === 0 || bytes.byteLength > MAX_IMAGE_BYTES) {
    throw new PollinationsError('Image size must be between 1 byte and 8 MB.', 400);
  }
  const mime = detectImageMime(bytes);
  if (!mime) {
    throw new PollinationsError('Uploaded image must be a valid PNG, JPEG, or WEBP file.', 400);
  }
  return { bytes, mime };
}

function loadSourceImage(input: PollinationsEditInput): {
  bytes: Buffer;
  mime: 'image/png' | 'image/jpeg' | 'image/webp';
} {
  if (input.imageBase64 && input.imageBase64.trim()) {
    return decodeBase64Image(input.imageBase64);
  }
  if (input.thumbnailName && input.thumbnailName.trim()) {
    const filePath = resolveInsideThumbnails(input.thumbnailName);
    if (!fs.existsSync(filePath)) {
      throw new PollinationsError('Selected thumbnail image was not found.', 404);
    }
    const bytes = fs.readFileSync(filePath);
    if (bytes.byteLength === 0 || bytes.byteLength > MAX_IMAGE_BYTES) {
      throw new PollinationsError('Selected thumbnail exceeds the 8 MB limit.', 400);
    }
    const mime = detectImageMime(bytes);
    if (!mime) {
      throw new PollinationsError('Selected thumbnail is not a valid PNG, JPEG, or WEBP image.', 400);
    }
    return { bytes, mime };
  }
  throw new PollinationsError('Choose one of your saved images or upload an image first.', 400);
}

export function buildPreservationPrompt(userPrompt: string, strictPreserve = true): string {
  const clean = userPrompt.replace(/\s+/g, ' ').trim();
  if (!strictPreserve) return clean;
  return (
    `Keep EVERY existing element, subject, face, object, composition, camera angle, colors, lighting, ` +
    `shadows, and background of this exact image completely identical and unchanged. ` +
    `ONLY apply this exact edit: ${clean}. ` +
    `Do NOT alter, remove, crop, replace, blur, or restyle any other part of the image.`
  );
}

function normalizeModel(rawModel?: string): PollinationsEditModel {
  const clean = (rawModel || '').trim();
  if (!clean) return 'kontext';
  if ((ALLOWED_POLLINATIONS_MODELS as readonly string[]).includes(clean)) {
    return clean as PollinationsEditModel;
  }
  throw new PollinationsError(
    `Unsupported model '${clean}'. Choose one of: ${ALLOWED_POLLINATIONS_MODELS.join(', ')}.`,
    400,
  );
}

function isSafePollinationsResultUrl(rawUrl: string): boolean {
  try {
    const u = new URL(rawUrl);
    if (u.protocol !== 'https:') return false;
    const host = u.hostname.toLowerCase();
    return (
      host === 'pollinations.ai' ||
      host.endsWith('.pollinations.ai') ||
      host === 'media.pollinations.ai'
    );
  } catch {
    return false;
  }
}

function sanitizeUpstreamError(status: number, bodyText: string): string {
  const clipped = bodyText.replace(/\s+/g, ' ').trim().slice(0, 220);
  if (status === 401 || status === 403) {
    return 'Pollinations AI rejected the API key (check POLLINATIONS_API_KEY and account credits).';
  }
  if (status === 402) {
    return 'Pollinations AI account needs more credits for this model.';
  }
  if (status === 429) {
    return 'Pollinations AI rate limit reached — wait a few seconds and try again.';
  }
  try {
    const parsed = JSON.parse(bodyText) as { error?: { message?: string } | string; message?: string };
    const msg =
      typeof parsed.error === 'string'
        ? parsed.error
        : parsed.error?.message || parsed.message || '';
    if (msg) return `Pollinations AI (${status}): ${msg.slice(0, 200)}`;
  } catch {
    // ignore non-JSON body
  }
  return `Pollinations AI request failed (${status})${clipped ? `: ${clipped}` : '.'}`;
}

async function parseEditResponse(resp: Response): Promise<{
  bytes: Buffer;
  mime: 'image/png' | 'image/jpeg' | 'image/webp';
}> {
  const contentType = (resp.headers.get('content-type') || '').toLowerCase();
  if (contentType.startsWith('image/')) {
    const buf = Buffer.from(await resp.arrayBuffer());
    const mime = detectImageMime(buf);
    if (!mime) {
      throw new PollinationsError('Pollinations AI returned invalid image bytes.', 502);
    }
    return { bytes: buf, mime };
  }

  const json = (await resp.json()) as {
    data?: Array<{ b64_json?: string; url?: string }>;
  };
  const first = json.data?.[0];
  if (first?.b64_json) {
    return decodeBase64Image(first.b64_json);
  }
  if (first?.url) {
    if (!isSafePollinationsResultUrl(first.url)) {
      throw new PollinationsError('Pollinations AI returned a disallowed image URL host.', 502);
    }
    const imgResp = await fetch(first.url, { signal: AbortSignal.timeout(30_000) });
    if (!imgResp.ok) {
      throw new PollinationsError(`Could not download generated image (${imgResp.status}).`, 502);
    }
    const buf = Buffer.from(await imgResp.arrayBuffer());
    if (buf.byteLength === 0 || buf.byteLength > MAX_IMAGE_BYTES) {
      throw new PollinationsError('Generated image exceeded allowed size limits.', 502);
    }
    const mime = detectImageMime(buf);
    if (!mime) {
      throw new PollinationsError('Generated image file could not be verified.', 502);
    }
    return { bytes: buf, mime };
  }
  throw new PollinationsError('Pollinations AI response did not include an edited image.', 502);
}

export async function editImageWithPollinations(
  input: PollinationsEditInput,
): Promise<PollinationsEditResult> {
  const apiKey = getApiKey();
  const prompt = String(input.prompt || '').replace(/\s+/g, ' ').trim();
  if (!prompt) {
    throw new PollinationsError('Enter what you want to add or change in the image.', 400);
  }
  if (prompt.length > MAX_PROMPT_LENGTH) {
    throw new PollinationsError(`Edit prompt must be ${MAX_PROMPT_LENGTH} characters or fewer.`, 400);
  }

  const model = normalizeModel(input.model);
  const { bytes, mime } = loadSourceImage(input);
  const strictPreserve = input.strictPreserve !== false;
  const appliedPrompt = buildPreservationPrompt(prompt, strictPreserve);
  const started = Date.now();

  const dataUri = `data:${mime};base64,${bytes.toString('base64')}`;
  const payload: Record<string, unknown> = {
    model,
    prompt: appliedPrompt,
    image: dataUri,
  };
  if (typeof input.seed === 'number' && Number.isFinite(input.seed)) {
    payload.seed = Math.max(0, Math.floor(input.seed));
  }

  let resp: Response;
  try {
    resp = await fetch(POLLINATIONS_EDITS_URL, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${apiKey}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : 'network error';
    throw new PollinationsError(`Could not reach Pollinations AI: ${msg}`, 502);
  }

  // Fallback to multipart form upload if the gateway rejects JSON base64 formatting with 400/415/422.
  if (resp.status === 400 || resp.status === 415 || resp.status === 422) {
    const form = new FormData();
    form.append('model', model);
    form.append('prompt', appliedPrompt);
    const ext = mimeToExt(mime).replace('.', '');
    const ab = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer;
    form.append('image', new Blob([ab], { type: mime }), `source.${ext}`);
    try {
      const retryResp = await fetch(POLLINATIONS_EDITS_URL, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${apiKey}`,
        },
        body: form,
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
      });
      resp = retryResp;
    } catch {
      // keep original resp status handling below
    }
  }

  if (!resp.ok) {
    const errBody = await resp.text().catch(() => '');
    throw new PollinationsError(sanitizeUpstreamError(resp.status, errBody), resp.status >= 400 && resp.status < 600 ? resp.status : 502);
  }

  const out = await parseEditResponse(resp);
  return {
    model,
    prompt,
    appliedPrompt,
    mimeType: out.mime,
    dataUrl: `data:${out.mime};base64,${out.bytes.toString('base64')}`,
    bytes: out.bytes.byteLength,
    elapsedMs: Date.now() - started,
  };
}

export function saveEditedThumbnail(imageBase64: string, label?: string): SavedThumbnailItem {
  const { bytes, mime } = decodeBase64Image(imageBase64);
  if (bytes.byteLength > 2 * 1024 * 1024) {
    throw new PollinationsError(
      'Image exceeds YouTube’s 2 MB thumbnail limit. Download it directly instead.',
      400,
    );
  }
  fs.mkdirSync(THUMBNAILS_DIR, { recursive: true });
  const slug = String(label || 'edited')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 28) || 'edited';
  const hash = crypto.createHash('sha256').update(bytes).digest('hex').slice(0, 8);
  const ext = mimeToExt(mime);
  const fileName = `edit_${slug}_${hash}${ext}`;
  const fullPath = resolveInsideThumbnails(fileName);
  if (!fs.existsSync(fullPath)) {
    fs.writeFileSync(fullPath, bytes);
  }
  return {
    name: fileName,
    url: `/assets/thumbnails/${encodeURIComponent(fileName)}`,
    bytes: bytes.byteLength,
  };
}
