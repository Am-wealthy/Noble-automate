import 'dotenv/config';
import express from 'express';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { GoogleGenAI } from '@google/genai';
import type {
  CameraMotion,
  ChannelConfig,
  DocumentaryScript,
  PipelineJob,
  RuntimeStatus,
  TransitionType,
  VideoFormat,
} from './src/types/studio.ts';
import {
  ALLOWED_MOTIONS,
  ALLOWED_TRANSITIONS,
  calculateChapterTimestamps,
  enforceDynamicPacing,
  normalizeHashtags,
  normalizeTwoWordKeyword,
  toExportDocumentaryJson,
  validateChannelConfigInput,
  validateDocumentaryScriptStructure,
} from './src/utils/studioLogic.ts';
import { SEED_JOBS, SEED_SCRIPTS } from './server/seedData.ts';
import {
  dispatchGitHubWorkflow,
  getGitHubWorkflowRuns,
  getRemoteDashboardState,
  saveRemoteDashboardState,
} from './server/githubControl.ts';
import { searchOpenMedia } from './server/openMedia.ts';
import {
  CloudflareFluxError,
  generateWithCloudflareFlux2Dev,
} from './server/cloudflareFlux.ts';
import {
  PollinationsError,
  editImageWithPollinations,
  isPollinationsConfigured,
  listSavedThumbnails,
  saveEditedThumbnail,
} from './server/pollinations.ts';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT_DIR = path.resolve(__dirname);
const CONFIG_DIR = path.join(ROOT_DIR, 'config');
const CONFIG_PATH = path.join(CONFIG_DIR, 'channel_config.json');
const DATA_DIR = path.join(ROOT_DIR, 'data');
const STORE_PATH = path.join(DATA_DIR, 'studio_store.json');
const OUTPUT_DIR = path.join(ROOT_DIR, 'output');
const PIPELINE_SCRIPT = path.join(ROOT_DIR, 'pipeline', 'render_video.py');
const GENERATE_SCRIPT = path.join(ROOT_DIR, 'pipeline', 'generate_script.py');
const WORKFLOW_FILE = path.join(ROOT_DIR, '.github', 'workflows', 'daily_video.yml');
const ARCHITECTURE_FILE = path.join(ROOT_DIR, 'ARCHITECTURE.md');
const REQUIREMENTS_FILE = path.join(ROOT_DIR, 'pipeline', 'requirements.txt');

interface StudioStore {
  scripts: DocumentaryScript[];
  jobs: PipelineJob[];
}

const DEFAULT_CONFIG: ChannelConfig = {
  niche: 'Business, Technology & Wealth Psychology',
  videosPerDay: 1,
  autoScheduleEnabled: true,
  dailyRunUtcHour: 13,
  voice: 'en-US-AndrewMultilingualNeural',
  bgmVolume: 0.08,
  xfadeDurationSec: 0.75,
  privacyStatus: 'private',
  categoryId: '27',
  updatedAt: new Date().toISOString(),
};

const CORE_SCRIPT_RULES = `CORE RULES (APPLY STRICTLY TO ANY CHOSEN TOPIC):
1. Lock onto the single chosen topic from the first word to the last—never drift off-context, ramble, or repeat the same point in circles.
2. Explain every idea so simply and clearly that even a child can understand it, while still delivering real, useful value.
3. Every sentence must add new information directly tied to the topic; delete all fluff, filler, and vague intros (never start with "Hello guys" or "Welcome back").
4. Pair every spoken line with a specific visual_cue ([VISUAL / B-ROLL] description) AND a concrete 2-word visual_keyword so the video clips on screen always match the exact point being made.
5. Keep the pace fast by changing the visual or camera action every 3 to 5 seconds.
6. Use the "Curiosity Gap" (Open Loops): tease a payoff early so viewers stay until the end (e.g., "The third reason is the most surprising" or "The real reason happens at the very end"), while staying 100% on the main topic.
7. Include crisp on_screen_text ([ON-SCREEN TEXT] highlight, 2-5 words) and subtle sfx_music_cue ([SFX / MUSIC] cue) for every scene.
8. Include 3 to 5 specific hashtags matching the exact topic.`;

const DOCUMENTARY_SYSTEM_INSTRUCTION = `You are an elite YouTube Documentary Director and Clear Explainer specializing in viral Long-Form videos (8 to 12 minutes long).

${CORE_SCRIPT_RULES}

LONG-FORM REQUIREMENTS:
- Provide a single-line chosen_topic.
- Provide a short, clear clickable video_title under 65 characters containing the main topic keyword.
- Provide thumbnail_idea: a simple, high-contrast visual concept + 2 to 3 bold words.
- Provide hook_line (5-Second Hook): 1 punchy sentence delivering the title's promise + the strongest [VISUAL] cue right away.
- Structure into 5 distinct chapters, with 5 to 6 fast-paced scenes per chapter (25 to 30 scenes total). Keep lines direct and clear, alternating camera_motion ("zoom_in" vs "zoom_out") and transitions ("fade", "dissolve", "wipeleft", "smoothup").
- Provide ending_comment_prompt: 1-sentence main takeaway + 1 easy question to spark comments.
- Provide 3 to 5 specific hashtags matching the exact topic.

OUTPUT ONLY VALID JSON (NO MARKDOWN, NO EXTRA TEXT).`;

const SHORTS_SYSTEM_INSTRUCTION = `You are an elite YouTube Shorts Director and Clear Explainer specializing in high-retention vertical Shorts (45 to 60 seconds).

${CORE_SCRIPT_RULES}

SHORT-FORM REQUIREMENTS:
- Provide a single-line chosen_topic.
- Provide a short, clear clickable video_title under 90 characters containing the main topic keyword and #Shorts.
- Leave thumbnail_idea empty ("").
- Provide hook_line (3-Second Hook): 1 punchy sentence stating the exact topic + the strongest [VISUAL] cue right away.
- Structure into 1 chapter with 8 to 12 rapid-fire scenes (each spoken line ~3 to 5 seconds, 10 to 16 words).
- CRITICAL LOOP RULE: Write the final scene's spoken line so it loops smoothly back into the opening 3-Second Hook.
- Provide ending_comment_prompt: 1-sentence takeaway that loops into the opening hook + 1 easy question to spark comments.
- Provide 3 to 5 specific hashtags matching the exact topic (include #Shorts).

OUTPUT ONLY VALID JSON (NO MARKDOWN, NO EXTRA TEXT).`;

const SCRIPT_SCENE_SCHEMA = {
  type: 'object',
  required: [
    'scene_number',
    'narration',
    'visual_keyword',
    'visual_cue',
    'on_screen_text',
    'sfx_music_cue',
    'camera_motion',
    'transition',
  ],
  properties: {
    scene_number: { type: 'integer' },
    narration: { type: 'string' },
    visual_keyword: { type: 'string' },
    visual_cue: { type: 'string' },
    on_screen_text: { type: 'string' },
    sfx_music_cue: { type: 'string' },
    camera_motion: { type: 'string', enum: [...ALLOWED_MOTIONS] },
    transition: { type: 'string', enum: [...ALLOWED_TRANSITIONS] },
  },
};

const SCRIPT_JSON_SCHEMA = {
  type: 'object',
  required: [
    'chosen_topic',
    'video_title',
    'thumbnail_idea',
    'hook_line',
    'youtube_description',
    'ending_comment_prompt',
    'hashtags',
    'tags',
    'chapters',
  ],
  properties: {
    chosen_topic: { type: 'string' },
    video_title: { type: 'string' },
    thumbnail_idea: { type: 'string' },
    hook_line: { type: 'string' },
    youtube_description: { type: 'string' },
    ending_comment_prompt: { type: 'string' },
    hashtags: { type: 'array', items: { type: 'string' } },
    tags: { type: 'array', items: { type: 'string' } },
    chapters: {
      type: 'array',
      items: {
        type: 'object',
        required: ['chapter_number', 'chapter_title', 'scenes'],
        properties: {
          chapter_number: { type: 'integer' },
          chapter_title: { type: 'string' },
          scenes: {
            type: 'array',
            items: SCRIPT_SCENE_SCHEMA,
          },
        },
      },
    },
  },
};

function ensureDirectories(): void {
  fs.mkdirSync(CONFIG_DIR, { recursive: true });
  fs.mkdirSync(DATA_DIR, { recursive: true });
  fs.mkdirSync(OUTPUT_DIR, { recursive: true });
}

function readChannelConfig(): ChannelConfig {
  ensureDirectories();
  try {
    if (fs.existsSync(CONFIG_PATH)) {
      const parsed = JSON.parse(fs.readFileSync(CONFIG_PATH, 'utf-8')) as Partial<ChannelConfig>;
      return {
        ...DEFAULT_CONFIG,
        ...parsed,
        privacyStatus: 'private',
      };
    }
  } catch (err) {
    console.error('Failed to read channel config, using defaults:', err);
  }
  fs.writeFileSync(CONFIG_PATH, JSON.stringify(DEFAULT_CONFIG, null, 2), 'utf-8');
  return DEFAULT_CONFIG;
}

function writeChannelConfig(config: ChannelConfig): void {
  ensureDirectories();
  fs.writeFileSync(CONFIG_PATH, JSON.stringify({ ...config, privacyStatus: 'private' }, null, 2), 'utf-8');
}

function readStore(): StudioStore {
  ensureDirectories();
  try {
    if (fs.existsSync(STORE_PATH)) {
      const parsed = JSON.parse(fs.readFileSync(STORE_PATH, 'utf-8')) as Partial<StudioStore>;
      if (
        Array.isArray(parsed.scripts) &&
        parsed.scripts.every((s) => typeof s?.video_title === 'string' && Array.isArray(s?.chapters))
      ) {
        return {
          scripts: parsed.scripts,
          jobs: Array.isArray(parsed.jobs) ? parsed.jobs : [...SEED_JOBS],
        };
      }
    }
  } catch (err) {
    console.error('Failed to read studio store, re-seeding:', err);
  }
  const initial: StudioStore = { scripts: [...SEED_SCRIPTS], jobs: [...SEED_JOBS] };
  fs.writeFileSync(STORE_PATH, JSON.stringify(initial, null, 2), 'utf-8');
  return initial;
}

function writeStore(store: StudioStore): void {
  ensureDirectories();
  fs.writeFileSync(STORE_PATH, JSON.stringify(store, null, 2), 'utf-8');
}

function commandExists(cmd: string): boolean {
  try {
    execFileSync('which', [cmd], { stdio: 'ignore' });
    return true;
  } catch {
    return false;
  }
}

function getRuntimeStatus(): RuntimeStatus {
  return {
    geminiKeyConfigured: Boolean(process.env.GEMINI_API_KEY?.trim()),
    pexelsKeyConfigured: Boolean(process.env.PEXELS_API_KEY?.trim()),
    youtubeOAuthConfigured: Boolean(
      process.env.YOUTUBE_CLIENT_ID?.trim() &&
        process.env.YOUTUBE_CLIENT_SECRET?.trim() &&
        process.env.YOUTUBE_REFRESH_TOKEN?.trim()
    ),
    pythonAvailable: commandExists('python3'),
    ffmpegAvailable: commandExists('ffmpeg'),
    ffprobeAvailable: commandExists('ffprobe'),
    edgeTtsAvailable: commandExists('edge-tts'),
  };
}

function confineInside(targetPath: string, baseDir: string): string {
  const resolvedTarget = path.resolve(targetPath);
  const resolvedBase = path.resolve(baseDir);
  if (!resolvedTarget.startsWith(resolvedBase + path.sep)) {
    throw new Error('Resolved path escapes allowed directory boundary.');
  }
  return resolvedTarget;
}

function sanitizeGeneratedScript(
  raw: Record<string, unknown>,
  niche: string,
  format: VideoFormat = 'long'
): DocumentaryScript {
  const chaptersRaw = Array.isArray(raw.chapters) ? raw.chapters : [];
  const maxChapters = format === 'short' ? 1 : 5;
  const maxScenes = format === 'short' ? 14 : 6;
  let globalIdx = 0;

  const rawChapters = chaptersRaw.slice(0, maxChapters).map((chObj, cIdx) => {
    const ch = (chObj && typeof chObj === 'object' ? chObj : {}) as Record<string, unknown>;
    const scenesRaw = Array.isArray(ch.scenes) ? ch.scenes : [];
    const scenes = scenesRaw.slice(0, maxScenes).map((scObj, sIdx) => {
      const sc = (scObj && typeof scObj === 'object' ? scObj : {}) as Record<string, unknown>;
      const motionRaw = String(sc.camera_motion ?? '') as CameraMotion;
      const transRaw = String(sc.transition ?? '') as TransitionType;
      const fallbackMotion: CameraMotion = globalIdx % 2 === 0 ? 'zoom_in' : 'zoom_out';
      const fallbackTrans: TransitionType =
        ALLOWED_TRANSITIONS[globalIdx % ALLOWED_TRANSITIONS.length];
      globalIdx += 1;

      const visualCue = String(sc.visual_cue ?? '').trim();
      const onScreenText = String(sc.on_screen_text ?? '').trim();
      const sfxMusicCue = String(sc.sfx_music_cue ?? '').trim();

      return {
        scene_number: sIdx + 1,
        narration: String(sc.narration ?? '').trim(),
        visual_keyword: normalizeTwoWordKeyword(String(sc.visual_keyword ?? '')),
        camera_motion: ALLOWED_MOTIONS.includes(motionRaw) ? motionRaw : fallbackMotion,
        transition: ALLOWED_TRANSITIONS.includes(transRaw) ? transRaw : fallbackTrans,
        ...(visualCue ? { visual_cue: visualCue } : {}),
        ...(onScreenText ? { on_screen_text: onScreenText } : {}),
        ...(sfxMusicCue ? { sfx_music_cue: sfxMusicCue } : {}),
      };
    });

    return {
      chapter_number: cIdx + 1,
      chapter_title: String(ch.chapter_title ?? (format === 'short' ? 'Short Script' : `Chapter ${cIdx + 1}`)).trim(),
      scenes,
    };
  });

  const chapters = enforceDynamicPacing(rawChapters);
  const now = new Date().toISOString();
  const id = `doc-${crypto.randomBytes(5).toString('hex')}`;
  const maxTitleLen = format === 'short' ? 100 : 65;
  let titleStr = String(raw.video_title ?? `${niche} Explained`).trim();
  if (format === 'short' && !/#shorts/i.test(titleStr)) {
    titleStr = `${titleStr} #Shorts`.trim();
  }
  if (titleStr.length > maxTitleLen) {
    titleStr = titleStr.slice(0, maxTitleLen - 1).trim();
  }

  const chosenTopic = String(raw.chosen_topic ?? titleStr).trim().replace(/\s+/g, ' ');
  const hashtags = normalizeHashtags(
    format === 'short'
      ? ['#Shorts', ...(Array.isArray(raw.hashtags) ? raw.hashtags : [])]
      : raw.hashtags,
    chosenTopic
  );

  return {
    id,
    video_format: format,
    chosen_topic: chosenTopic,
    video_title: titleStr,
    thumbnail_idea: format === 'short' ? '' : String(raw.thumbnail_idea ?? '').trim(),
    hook_line: String(raw.hook_line ?? '').trim(),
    youtube_description: String(raw.youtube_description ?? '').trim(),
    ending_comment_prompt: String(raw.ending_comment_prompt ?? '').trim(),
    hashtags,
    tags: Array.isArray(raw.tags)
      ? raw.tags.map((t) => String(t).trim()).filter(Boolean).slice(0, 15)
      : hashtags.map((h) => h.replace(/^#/, '')),
    niche,
    model: 'gemini-helium',
    createdAt: now,
    updatedAt: now,
    chapters,
  };
}

function getGeminiClient(): GoogleGenAI {
  const apiKey = process.env.GEMINI_API_KEY?.trim();
  if (!apiKey) {
    const err = new Error('GEMINI_API_KEY is not configured in the server environment.');
    (err as Error & { statusCode?: number }).statusCode = 503;
    throw err;
  }
  return new GoogleGenAI({
    apiKey,
    httpOptions: { headers: { 'User-Agent': 'aistudio-build' } },
  });
}

function isValidScriptId(id: string): boolean {
  return /^[a-zA-Z0-9_-]{3,80}$/.test(id);
}

const app = express();
const defaultJsonParser = express.json({ limit: '2mb' });
app.use((req, res, next) => {
  if (req.path === '/api/images/generate') {
    next();
    return;
  }
  defaultJsonParser(req, res, next);
});

app.get('/api/health', (_req, res) => {
  res.json({ ok: true });
});

app.get('/api/runtime-status', (_req, res) => {
  res.json(getRuntimeStatus());
});

app.get('/api/config', (_req, res) => {
  res.json(readChannelConfig());
});

app.put('/api/config', (req, res) => {
  const validation = validateChannelConfigInput(req.body ?? {});
  if (!validation.valid || !validation.normalized) {
    res.status(400).json({ error: 'Invalid channel configuration.', fields: validation.errors });
    return;
  }
  const existing = readChannelConfig();
  const updated: ChannelConfig = {
    ...existing,
    ...validation.normalized,
    privacyStatus: 'private',
    updatedAt: new Date().toISOString(),
  };
  writeChannelConfig(updated);
  res.json(updated);
});

app.get('/api/scripts', (_req, res) => {
  const store = readStore();
  res.json(store.scripts);
});

app.get('/api/scripts/:id', (req, res) => {
  if (!isValidScriptId(req.params.id)) {
    res.status(400).json({ error: 'Invalid script identifier.' });
    return;
  }
  const store = readStore();
  const found = store.scripts.find((s) => s.id === req.params.id);
  if (!found) {
    res.status(404).json({ error: 'Script not found.' });
    return;
  }
  res.json(found);
});

app.put('/api/scripts/:id', (req, res) => {
  if (!isValidScriptId(req.params.id)) {
    res.status(400).json({ error: 'Invalid script identifier.' });
    return;
  }
  const store = readStore();
  const idx = store.scripts.findIndex((s) => s.id === req.params.id);
  if (idx === -1) {
    res.status(404).json({ error: 'Script not found.' });
    return;
  }

  const incoming = req.body as Partial<DocumentaryScript>;
  const existing = store.scripts[idx];
  const mergedFormat: VideoFormat = incoming.video_format === 'short' || existing.video_format === 'short' ? 'short' : 'long';
  const merged: DocumentaryScript = {
    ...existing,
    video_format: mergedFormat,
    chosen_topic:
      typeof incoming.chosen_topic === 'string'
        ? incoming.chosen_topic.trim()
        : existing.chosen_topic,
    thumbnail_idea:
      typeof incoming.thumbnail_idea === 'string'
        ? incoming.thumbnail_idea.trim()
        : existing.thumbnail_idea,
    hook_line:
      typeof incoming.hook_line === 'string'
        ? incoming.hook_line.trim()
        : existing.hook_line,
    ending_comment_prompt:
      typeof incoming.ending_comment_prompt === 'string'
        ? incoming.ending_comment_prompt.trim()
        : existing.ending_comment_prompt,
    hashtags: Array.isArray(incoming.hashtags)
      ? normalizeHashtags(incoming.hashtags, incoming.chosen_topic || existing.chosen_topic || existing.video_title)
      : existing.hashtags,
    video_title:
      typeof incoming.video_title === 'string' && incoming.video_title.trim()
        ? incoming.video_title.trim()
        : existing.video_title,
    youtube_description:
      typeof incoming.youtube_description === 'string'
        ? incoming.youtube_description.trim()
        : existing.youtube_description,
    tags: Array.isArray(incoming.tags)
      ? incoming.tags.map((t) => String(t).trim()).filter(Boolean)
      : existing.tags,
    chapters: Array.isArray(incoming.chapters)
      ? enforceDynamicPacing(incoming.chapters)
      : existing.chapters,
    updatedAt: new Date().toISOString(),
  };

  const check = validateDocumentaryScriptStructure(merged, mergedFormat);
  if (!check.valid) {
    res.status(400).json({ error: 'Script failed structural validation.', details: check.errors });
    return;
  }

  store.scripts[idx] = merged;
  writeStore(store);
  res.json(merged);
});

app.delete('/api/scripts/:id', (req, res) => {
  if (!isValidScriptId(req.params.id)) {
    res.status(400).json({ error: 'Invalid script identifier.' });
    return;
  }
  const store = readStore();
  const nextScripts = store.scripts.filter((s) => s.id !== req.params.id);
  if (nextScripts.length === store.scripts.length) {
    res.status(404).json({ error: 'Script not found.' });
    return;
  }
  store.scripts = nextScripts;
  writeStore(store);
  res.json({ deletedId: req.params.id });
});

app.post('/api/scripts/generate', async (req, res) => {
  const cfg = readChannelConfig();
  const nicheInput = typeof req.body?.niche === 'string' ? req.body.niche.trim() : cfg.niche;
  const topicAngle = typeof req.body?.topicAngle === 'string' ? req.body.topicAngle.trim() : '';
  const format: VideoFormat = req.body?.format === 'short' ? 'short' : 'long';

  if (nicheInput.length < 3 || nicheInput.length > 100) {
    res.status(400).json({ error: 'Enter a channel niche between 3 and 100 characters.' });
    return;
  }

  try {
    const ai = getGeminiClient();
    const existingStore = readStore();
    const pastTitles = Array.from(
      new Set(
        existingStore.scripts
          .map((s) => s.video_title.trim())
          .filter(Boolean)
      )
    );
    const pastTitlesList =
      pastTitles.length > 0
        ? pastTitles.map((title, index) => `${index + 1}. ${title}`).join('\n')
        : 'None yet.';

    const focusLine = topicAngle ? `\nExact topic focus: ${topicAngle}` : '';
    const formatTask =
      format === 'short'
        ? 'Generate ONE high-retention 45-60s YouTube Short (1 chapter, 8-12 fast 3-5s scenes, 3-second hook, smooth ending loop back into the opening hook, on_screen_text, subtle sfx_music_cue, and 3-5 topic hashtags).'
        : 'Generate ONE high-retention Long-Form YouTube script (5 chapters, 25-30 fast scenes, Thumbnail Idea with 2-3 bold words, 5-second hook, curiosity gap open loops, visual_cue + on_screen_text + subtle sfx_music_cue per scene, ending takeaway + comment question, and 3-5 topic hashtags).';

    const userPrompt = `Niche: ${nicheInput}.${focusLine}
Format: ${format === 'short' ? 'Short-Form (9:16 vertical, 45-60s)' : 'Long-Form (16:9 horizontal, 8-12m)'}
${formatTask}

IMPORTANT: Stay 100% locked on the single chosen topic from first word to last. Explain simply enough for a child while delivering real value. Do NOT repeat or overlap with any of these previously published titles:
${pastTitlesList}`;

    const interaction = await ai.interactions.create({
      model: 'gemini-helium',
      system_instruction: format === 'short' ? SHORTS_SYSTEM_INSTRUCTION : DOCUMENTARY_SYSTEM_INSTRUCTION,
      input: userPrompt,
      response_format: {
        type: 'text',
        mime_type: 'application/json',
        schema: SCRIPT_JSON_SCHEMA,
      },
      store: false,
    });

    const rawText = interaction.output_text?.trim();
    if (!rawText) {
      res.status(502).json({ error: 'Gemini returned an empty response. Please try again.' });
      return;
    }

    const parsedJson = JSON.parse(rawText) as Record<string, unknown>;
    const normalized = sanitizeGeneratedScript(parsedJson, nicheInput, format);
    const validation = validateDocumentaryScriptStructure(normalized, format);
    if (!validation.valid) {
      res.status(502).json({
        error:
          format === 'short'
            ? 'Generated Short script did not satisfy the 1-chapter / 6–14 scene contract.'
            : 'Generated script did not satisfy the exact 5-chapter / 25–30 scene contract.',
        details: validation.errors,
      });
      return;
    }

    const store = readStore();
    store.scripts.unshift(normalized);
    writeStore(store);
    res.status(201).json(normalized);
  } catch (err) {
    const errorObj = err as Error & { statusCode?: number; status?: number };
    const status = errorObj.statusCode ?? errorObj.status ?? 500;
    console.error('Gemini generation error:', errorObj.message);
    res.status(status >= 400 && status < 600 ? status : 500).json({
      error: errorObj.message || 'Failed to generate documentary script with Gemini 2.5 Flash.',
    });
  }
});

app.get('/api/jobs', (_req, res) => {
  const store = readStore();
  res.json(store.jobs);
});

app.get('/api/jobs/:id', (req, res) => {
  if (!isValidScriptId(req.params.id)) {
    res.status(400).json({ error: 'Invalid job identifier.' });
    return;
  }
  const store = readStore();
  const job = store.jobs.find((j) => j.id === req.params.id);
  if (!job) {
    res.status(404).json({ error: 'Job not found.' });
    return;
  }
  res.json(job);
});

app.post('/api/pipeline/render', (req, res) => {
  const scriptId = typeof req.body?.scriptId === 'string' ? req.body.scriptId.trim() : '';
  const mode = req.body?.mode === 'render' ? 'render' : 'dry-run';
  const uploadRequested = Boolean(req.body?.upload);

  if (!isValidScriptId(scriptId)) {
    res.status(400).json({ error: 'Provide a valid scriptId.' });
    return;
  }

  const store = readStore();
  const script = store.scripts.find((s) => s.id === scriptId);
  if (!script) {
    res.status(404).json({ error: 'Selected documentary script was not found.' });
    return;
  }

  const runtime = getRuntimeStatus();
  if (!runtime.pythonAvailable) {
    res.status(503).json({ error: 'python3 is not available on this host.' });
    return;
  }

  if (mode === 'render') {
    if (!runtime.ffmpegAvailable || !runtime.edgeTtsAvailable) {
      res.status(503).json({
        error:
          'Full MP4 rendering requires both ffmpeg and edge-tts installed locally. Use dry-run validation here, or trigger the GitHub Actions cloud workflow.',
      });
      return;
    }
    if (!runtime.pexelsKeyConfigured) {
      res.status(503).json({
        error: 'PEXELS_API_KEY is not configured in the server environment.',
      });
      return;
    }
    if (uploadRequested && !runtime.youtubeOAuthConfigured) {
      res.status(503).json({
        error:
          'YouTube Data API v3 OAuth secrets (YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN) are not configured on the server.',
      });
      return;
    }
  }

  const cfg = readChannelConfig();
  const jobId = `job-${crypto.randomBytes(5).toString('hex')}`;
  const jobDir = confineInside(path.join(OUTPUT_DIR, jobId), OUTPUT_DIR);
  fs.mkdirSync(jobDir, { recursive: true });
  const scriptFile = confineInside(path.join(jobDir, 'script.json'), OUTPUT_DIR);
  fs.writeFileSync(scriptFile, JSON.stringify(toExportDocumentaryJson(script), null, 2), 'utf-8');

  const computed = calculateChapterTimestamps(script.chapters, cfg.xfadeDurationSec);
  const job: PipelineJob = {
    id: jobId,
    scriptId: script.id,
    scriptTitle: script.video_title,
    mode,
    uploadRequested: mode === 'render' && uploadRequested,
    privacyStatus: 'private',
    status: 'running',
    startedAt: new Date().toISOString(),
    chapters: computed.chapters,
    logs: [
      `Queued ${mode} job ${jobId} for "${script.video_title}".`,
      `Exported exact FFmpeg script payload (${computed.chapters.length} chapters, ${script.chapters.reduce((n, c) => n + c.scenes.length, 0)} scenes).`,
      `Target upload privacy locked to "private".`,
    ],
  };

  store.jobs.unshift(job);
  writeStore(store);

  const args = [
    PIPELINE_SCRIPT,
    '--script',
    scriptFile,
    '--output-dir',
    jobDir,
    '--voice',
    cfg.voice,
    '--bgm-volume',
    String(cfg.bgmVolume),
    '--xfade',
    String(cfg.xfadeDurationSec),
    '--category-id',
    cfg.categoryId,
  ];
  if (mode === 'dry-run') {
    args.push('--dry-run');
  } else if (uploadRequested) {
    args.push('--upload');
  }

  const child = spawn('python3', args, {
    cwd: ROOT_DIR,
    env: process.env,
    shell: false,
  });

  const appendLog = (chunk: Buffer, prefix = '') => {
    const lines = chunk
      .toString('utf-8')
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter(Boolean);
    if (lines.length === 0) return;
    const latestStore = readStore();
    const target = latestStore.jobs.find((j) => j.id === jobId);
    if (target) {
      target.logs.push(...lines.map((l) => (prefix ? `${prefix}${l}` : l)));
      target.logs = target.logs.slice(-120);
      writeStore(latestStore);
    }
  };

  child.stdout.on('data', (d: Buffer) => appendLog(d));
  child.stderr.on('data', (d: Buffer) => appendLog(d, '[stderr] '));

  child.on('close', (code) => {
    const latestStore = readStore();
    const target = latestStore.jobs.find((j) => j.id === jobId);
    if (!target) return;
    target.completedAt = new Date().toISOString();
    if (code === 0) {
      target.status = 'completed';
      target.outputSummary =
        mode === 'dry-run'
          ? `Dry-run passed: ${computed.chapters.length} chapters, ${script.chapters.reduce((n, c) => n + c.scenes.length, 0)} scenes, alternating zoom_in/zoom_out verified.`
          : `Render completed with privacyStatus="private".`;
    } else {
      target.status = 'failed';
      target.error = `Pipeline exited with code ${code}.`;
    }
    writeStore(latestStore);
  });

  child.on('error', (err) => {
    const latestStore = readStore();
    const target = latestStore.jobs.find((j) => j.id === jobId);
    if (!target) return;
    target.completedAt = new Date().toISOString();
    target.status = 'failed';
    target.error = err.message;
    writeStore(latestStore);
  });

  res.status(202).json(job);
});

app.get('/api/github/state', async (_req, res) => {
  try {
    const data = await getRemoteDashboardState();
    res.setHeader('Cache-Control', 'no-store');
    res.json(data);
  } catch (err) {
    res.status(500).json({
      error: err instanceof Error ? err.message : 'Failed to load dashboard_state.json.',
    });
  }
});

app.put('/api/github/state', async (req, res) => {
  try {
    const result = await saveRemoteDashboardState(req.body ?? {});
    res.status(result.status).json(result.payload);
  } catch (err) {
    res.status(500).json({
      error: err instanceof Error ? err.message : 'Failed to save dashboard_state.json.',
    });
  }
});

app.post('/api/github/dispatch', async (req, res) => {
  try {
    const body = (req.body && typeof req.body === 'object' ? req.body : {}) as Record<
      string,
      unknown
    >;
    const result = await dispatchGitHubWorkflow({
      topicOverride: typeof body.topicOverride === 'string' ? body.topicOverride : undefined,
      notifySubscribersOverride:
        typeof body.notifySubscribersOverride === 'string'
          ? body.notifySubscribersOverride
          : undefined,
    });
    res.status(result.status).json(result.payload);
  } catch (err) {
    res.status(500).json({
      error: err instanceof Error ? err.message : 'Failed to trigger GitHub workflow.',
    });
  }
});

app.get('/api/github/runs', async (_req, res) => {
  try {
    const data = await getGitHubWorkflowRuns();
    res.setHeader('Cache-Control', 'no-store');
    res.json(data);
  } catch (err) {
    res.status(500).json({
      error: err instanceof Error ? err.message : 'Failed to load workflow runs.',
    });
  }
});

app.post('/api/images/generate', express.json({ limit: '8mb' }), async (req, res) => {
  try {
    const body = (req.body || {}) as Record<string, unknown>;
    const result = await generateWithCloudflareFlux2Dev({
      mode: body.mode === 'scene' ? 'scene' : body.mode === 'master' ? 'master' : undefined,
      prompt: typeof body.prompt === 'string' ? body.prompt : '',
      masterHeroBase64:
        typeof body.masterHeroBase64 === 'string' ? body.masterHeroBase64 : undefined,
      width: typeof body.width === 'number' ? body.width : undefined,
      height: typeof body.height === 'number' ? body.height : undefined,
      steps: typeof body.steps === 'number' ? body.steps : undefined,
    });
    res.setHeader('Cache-Control', 'no-store');
    res.json(result);
  } catch (err) {
    if (err instanceof CloudflareFluxError) {
      res.status(err.status).json({ error: err.message });
      return;
    }
    res.status(500).json({
      error: err instanceof Error ? err.message : 'Failed to generate image via Cloudflare Workers AI.',
    });
  }
});

app.get('/api/pollinations/status', (_req, res) => {
  res.setHeader('Cache-Control', 'no-store');
  res.json({
    configured: isPollinationsConfigured(),
    thumbnailsCount: listSavedThumbnails().length,
  });
});

app.get('/api/pollinations/thumbnails', (_req, res) => {
  res.setHeader('Cache-Control', 'no-store');
  res.json({
    thumbnails: listSavedThumbnails(),
  });
});

app.post('/api/pollinations/edit', express.json({ limit: '12mb' }), async (req, res) => {
  try {
    const body = (req.body || {}) as Record<string, unknown>;
    const result = await editImageWithPollinations({
      prompt: typeof body.prompt === 'string' ? body.prompt : '',
      model: typeof body.model === 'string' ? body.model : undefined,
      thumbnailName: typeof body.thumbnailName === 'string' ? body.thumbnailName : undefined,
      imageBase64: typeof body.imageBase64 === 'string' ? body.imageBase64 : undefined,
      seed: typeof body.seed === 'number' ? body.seed : undefined,
      strictPreserve: typeof body.strictPreserve === 'boolean' ? body.strictPreserve : true,
    });
    res.setHeader('Cache-Control', 'no-store');
    res.json(result);
  } catch (err) {
    if (err instanceof PollinationsError) {
      res.status(err.status).json({ error: err.message });
      return;
    }
    res.status(500).json({
      error: err instanceof Error ? err.message : 'Failed to edit image via Pollinations AI.',
    });
  }
});

app.post('/api/pollinations/save-thumbnail', express.json({ limit: '12mb' }), (req, res) => {
  try {
    const body = (req.body || {}) as Record<string, unknown>;
    const imageBase64 = typeof body.imageBase64 === 'string' ? body.imageBase64 : '';
    const label = typeof body.label === 'string' ? body.label : 'edited';
    const thumbnail = saveEditedThumbnail(imageBase64, label);
    res.setHeader('Cache-Control', 'no-store');
    res.json({ thumbnail });
  } catch (err) {
    if (err instanceof PollinationsError) {
      res.status(err.status).json({ error: err.message });
      return;
    }
    res.status(500).json({
      error: err instanceof Error ? err.message : 'Could not save edited thumbnail.',
    });
  }
});

app.get('/api/media/search', async (req, res) => {
  try {
    const q = typeof req.query.q === 'string' ? req.query.q.trim() : '';
    const rawKind = typeof req.query.kind === 'string' ? req.query.kind.trim().toLowerCase() : 'visual';
    const kind: 'visual' | 'sfx' | 'all' =
      rawKind === 'sfx' ? 'sfx' : rawKind === 'all' ? 'all' : 'visual';
    if (!q) {
      res.status(400).json({ error: 'Enter a search query.' });
      return;
    }
    const result = await searchOpenMedia({ query: q, kind });
    res.setHeader('Cache-Control', 'no-store');
    res.json(result);
  } catch (err) {
    res.status(502).json({
      error: err instanceof Error ? err.message : 'Unable to search Wikimedia/NASA media.',
    });
  }
});

app.get('/api/artifacts/:name', (req, res) => {
  const map: Record<string, { file: string; filename: string }> = {
    workflow: { file: WORKFLOW_FILE, filename: '.github/workflows/daily_video.yml' },
    daily_video: {
      file: path.join(ROOT_DIR, '.github', 'workflows', 'daily_video.yml'),
      filename: '.github/workflows/daily_video.yml',
    },
    auto_youtube: {
      file: path.join(ROOT_DIR, 'pipelines', 'auto_youtube.py'),
      filename: 'pipelines/auto_youtube.py',
    },
    open_media_fetcher: {
      file: path.join(ROOT_DIR, 'pipelines', 'open_media_fetcher.py'),
      filename: 'pipelines/open_media_fetcher.py',
    },
    voiceover_guard: {
      file: path.join(ROOT_DIR, 'pipelines', 'voiceover_guard.py'),
      filename: 'pipelines/voiceover_guard.py',
    },
    config: { file: CONFIG_PATH, filename: 'config/channel_config.json' },
    vercel_json: {
      file: path.join(ROOT_DIR, 'vercel.json'),
      filename: 'vercel.json',
    },
    dashboard_state: {
      file: path.join(ROOT_DIR, 'dashboard_state.json'),
      filename: 'dashboard_state.json',
    },
    render: { file: PIPELINE_SCRIPT, filename: 'pipeline/render_video.py' },
    generator: { file: GENERATE_SCRIPT, filename: 'pipeline/generate_script.py' },
    requirements: { file: REQUIREMENTS_FILE, filename: 'pipeline/requirements.txt' },
    architecture: { file: ARCHITECTURE_FILE, filename: 'ARCHITECTURE.md' },
  };
  const entry = map[req.params.name];
  if (!entry || !fs.existsSync(entry.file)) {
    res.status(404).json({ error: 'Artifact not found.' });
    return;
  }
  res.json({
    name: req.params.name,
    filename: entry.filename,
    content: fs.readFileSync(entry.file, 'utf-8'),
  });
});

async function startServer(): Promise<void> {
  const port = Number(process.env.PORT) || 3000;
  const isProd = process.env.NODE_ENV === 'production';

  if (isProd) {
    const distDir = path.join(ROOT_DIR, 'dist');
    app.use(express.static(distDir));
    app.get(/^(?!\/api).*/, (_req, res) => {
      res.sendFile(path.join(distDir, 'index.html'));
    });
  } else {
    const { createServer: createViteServer } = await import('vite');
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  }

  app.listen(port, '0.0.0.0', () => {
    console.log(`DocuStream Studio listening on http://localhost:${port}`);
  });
}

startServer().catch((err) => {
  console.error('Failed to start server:', err);
  process.exit(1);
});
