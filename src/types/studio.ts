export type CameraMotion = 'zoom_in' | 'zoom_out';

export type TransitionType = 'fade' | 'dissolve' | 'wipeleft' | 'smoothup';

export type VideoFormat = 'long' | 'short';

export interface SceneItem {
  scene_number: number;
  narration: string;
  visual_keyword: string;
  camera_motion: CameraMotion;
  transition: TransitionType;
  /** Specific [VISUAL / B-ROLL] cue describing exactly what appears on screen */
  visual_cue?: string;
  /** Optional [ON-SCREEN TEXT] highlight shown for this 3-5s beat */
  on_screen_text?: string;
  /** Optional subtle [SFX / MUSIC] cue paired with this beat */
  sfx_music_cue?: string;
}

export interface ChapterItem {
  chapter_number: number;
  chapter_title: string;
  scenes: SceneItem[];
}

/** Exact JSON contract exported to FFmpeg rendering engine and YouTube upload */
export interface DocumentaryScriptPayload {
  video_title: string;
  youtube_description: string;
  tags: string[];
  chapters: ChapterItem[];
}

/** Studio record wrapping the exact payload with dashboard metadata and scripting blueprint fields */
export interface DocumentaryScript extends DocumentaryScriptPayload {
  id: string;
  niche: string;
  model: string;
  video_format?: VideoFormat;
  chosen_topic?: string;
  thumbnail_idea?: string;
  hook_line?: string;
  ending_comment_prompt?: string;
  hashtags?: string[];
  thumbnailUrl?: string;
  createdAt: string;
  updatedAt: string;
}

export interface ChapterTimestamp {
  chapter_number: number;
  chapter_title: string;
  startSeconds: number;
  timestamp: string;
  sceneCount: number;
  durationSeconds: number;
}

export interface ChannelConfig {
  niche: string;
  videosPerDay: 1 | 2 | 3;
  autoScheduleEnabled: boolean;
  dailyRunUtcHour: number;
  voice: string;
  bgmVolume: number;
  xfadeDurationSec: number;
  privacyStatus: 'private';
  categoryId: string;
  updatedAt: string;
}

export type JobStatus = 'queued' | 'running' | 'completed' | 'failed';
export type JobMode = 'dry-run' | 'render';

export interface PipelineJob {
  id: string;
  scriptId: string;
  scriptTitle: string;
  mode: JobMode;
  uploadRequested: boolean;
  privacyStatus: 'private';
  status: JobStatus;
  startedAt: string;
  completedAt?: string;
  chapters?: ChapterTimestamp[];
  outputSummary?: string;
  logs: string[];
  error?: string;
}

export interface RuntimeStatus {
  geminiKeyConfigured: boolean;
  pexelsKeyConfigured: boolean;
  youtubeOAuthConfigured: boolean;
  pythonAvailable: boolean;
  ffmpegAvailable: boolean;
  ffprobeAvailable: boolean;
  edgeTtsAvailable: boolean;
}
