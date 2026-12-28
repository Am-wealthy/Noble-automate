import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildDailyCronExpression,
  buildFormattedScriptBlueprint,
  buildYoutubeDescription,
  calculateChapterTimestamps,
  countTotalScenes,
  enforceDynamicPacing,
  estimateSceneDurationSec,
  formatTimestamp,
  normalizeHashtags,
  normalizeTwoWordKeyword,
  toExportDocumentaryJson,
  validateChannelConfigInput,
  validateDocumentaryScriptStructure,
} from './studioLogic.ts';
import type { ChapterItem, DocumentaryScript } from '../types/studio.ts';

const SAMPLE_30_WORD_NARRATION =
  'At nine thirty on a quiet August morning, alarms began screaming across Wall Street trading desks as one powerful firm started losing nearly ten million dollars every single minute.';

function makeSampleChapters(): ChapterItem[] {
  let idx = 0;
  return [1, 2, 3, 4, 5].map((chNum) => ({
    chapter_number: chNum,
    chapter_title: `Chapter ${chNum} Title`,
    scenes: [1, 2, 3, 4, 5].map((scNum) => {
      const motion = idx % 2 === 0 ? 'zoom_in' : 'zoom_out';
      const transitions = ['fade', 'dissolve', 'wipeleft', 'smoothup'] as const;
      const transition = transitions[idx % transitions.length];
      idx += 1;
      return {
        scene_number: scNum,
        narration: SAMPLE_30_WORD_NARRATION,
        visual_keyword: 'server room',
        camera_motion: motion,
        transition,
      };
    }),
  }));
}

test('normalizeTwoWordKeyword enforces exactly 2 clean words', () => {
  assert.equal(normalizeTwoWordKeyword('Server Room Lights!'), 'server room');
  assert.equal(normalizeTwoWordKeyword('trader'), 'trader office');
  assert.equal(normalizeTwoWordKeyword('   '), 'server room');
});

test('estimateSceneDurationSec estimates ~10s for 30 words', () => {
  assert.equal(estimateSceneDurationSec(SAMPLE_30_WORD_NARRATION), 10);
});

test('formatTimestamp formats mm:ss and h:mm:ss cleanly', () => {
  assert.equal(formatTimestamp(0), '00:00');
  assert.equal(formatTimestamp(65), '01:05');
  assert.equal(formatTimestamp(3723), '1:02:03');
});

test('calculateChapterTimestamps uses estimated speech durations minus xfade overlap', () => {
  const chapters = makeSampleChapters();
  const { chapters: timeline, totalDurationSec } = calculateChapterTimestamps(chapters, 0.75);
  assert.equal(timeline.length, 5);
  assert.equal(timeline[0].timestamp, '00:00');
  // Chapter 1: 10 + 4 * (10 - 0.75) = 47s
  assert.equal(timeline[1].startSeconds, 47);
  assert.equal(timeline[1].timestamp, '00:47');
  // Total: 10 + 24 * 9.25 = 232s
  assert.equal(totalDurationSec, 232);
});

test('buildYoutubeDescription appends clickable chapters block', () => {
  const chapters = makeSampleChapters();
  const desc = buildYoutubeDescription(
    { youtube_description: 'A high-stakes tech collapse.', chapters },
    0.75
  );
  assert.match(desc, /^A high-stakes tech collapse\./);
  assert.match(desc, /Chapters:\n00:00 Chapter 1 Title/);
});

test('enforceDynamicPacing guarantees alternating zoom_in / zoom_out', () => {
  const broken = makeSampleChapters().map((ch) => ({
    ...ch,
    scenes: ch.scenes.map((sc) => ({ ...sc, camera_motion: 'zoom_in' as const })),
  }));
  const fixed = enforceDynamicPacing(broken);
  assert.equal(fixed[0].scenes[0].camera_motion, 'zoom_in');
  assert.equal(fixed[0].scenes[1].camera_motion, 'zoom_out');
  assert.equal(fixed[1].scenes[0].camera_motion, 'zoom_out');
});

test('validateDocumentaryScriptStructure enforces exact schema & alternating motion', () => {
  const chapters = makeSampleChapters();
  assert.equal(countTotalScenes({ chapters }), 25);
  const ok = validateDocumentaryScriptStructure({
    video_title: 'How One Switch Destroyed $440 Million in 45 Minutes',
    youtube_description: 'Two crisp investigative sentences explaining the story.',
    tags: ['business documentary', 'tech history'],
    chapters,
  });
  assert.equal(ok.valid, true);

  const tooLongTitle = validateDocumentaryScriptStructure({
    video_title: 'A'.repeat(66),
    youtube_description: 'Summary.',
    tags: [],
    chapters,
  });
  assert.equal(tooLongTitle.valid, false);
});

test('toExportDocumentaryJson outputs only the exact schema keys', () => {
  const exported = toExportDocumentaryJson({
    video_title: 'How One Switch Destroyed $440 Million in 45 Minutes',
    youtube_description: 'Summary.',
    tags: ['business documentary'],
    chapters: makeSampleChapters(),
  });
  assert.deepEqual(Object.keys(exported).sort(), [
    'chapters',
    'tags',
    'video_title',
    'youtube_description',
  ]);
  assert.deepEqual(Object.keys(exported.chapters[0]).sort(), [
    'chapter_number',
    'chapter_title',
    'scenes',
  ]);
  assert.deepEqual(Object.keys(exported.chapters[0].scenes[0]).sort(), [
    'camera_motion',
    'narration',
    'scene_number',
    'transition',
    'visual_keyword',
  ]);
});

test('validateChannelConfigInput rejects invalid count and niche', () => {
  const invalid = validateChannelConfigInput({
    niche: 'Hi',
    videosPerDay: 4 as 1,
    autoScheduleEnabled: true,
    dailyRunUtcHour: 13,
  });
  assert.equal(invalid.valid, false);
  assert.ok(invalid.errors.niche);
  assert.ok(invalid.errors.videosPerDay);
  assert.equal(buildDailyCronExpression(13), '0 13 * * *');
});

test('normalizeHashtags produces 3 to 5 unique hashtags', () => {
  const fromRaw = normalizeHashtags(['#Shorts', 'shorts', 'Jet Engine!', 'Airflow', 'Physics', 'Extra', 'Ignored'], 'jet engine');
  assert.deepEqual(fromRaw, ['#Shorts', '#JetEngine', '#Airflow', '#Physics', '#Extra']);

  const padded = normalizeHashtags(['#Batteries'], 'Lithium Battery Fires');
  assert.ok(padded.length >= 3 && padded.length <= 5);
  assert.equal(padded[0], '#Batteries');
});

test('buildFormattedScriptBlueprint includes all required Long-Form and Short-Form sections', () => {
  const shortScript: DocumentaryScript = {
    id: 'short-1',
    niche: 'Science',
    model: 'gemini-2.5-flash',
    video_format: 'short',
    chosen_topic: 'How lightning forms in storm clouds',
    video_title: 'How Lightning Really Starts #Shorts',
    hook_line: 'Lightning starts inside ice bouncing in dark clouds. [VISUAL: storm cloud lightning]',
    youtube_description: 'Simple explanation of lightning.',
    ending_comment_prompt: 'That tiny spark builds until the sky flashes—which storm sound scares you most?',
    hashtags: ['#Shorts', '#Lightning', '#Weather'],
    tags: ['shorts', 'lightning'],
    createdAt: '2026-12-28T00:00:00.000Z',
    updatedAt: '2026-12-28T00:00:00.000Z',
    chapters: [
      {
        chapter_number: 1,
        chapter_title: 'Short Script',
        scenes: [
          {
            scene_number: 1,
            narration: 'Lightning starts when ice bumps inside a storm cloud.',
            visual_keyword: 'storm cloud',
            visual_cue: 'Close-up of ice crystals colliding inside thunderclouds',
            on_screen_text: 'ICE MAKES SPARKS',
            sfx_music_cue: 'Subtle low thunder rumble',
            camera_motion: 'zoom_in',
            transition: 'fade',
          },
        ],
      },
    ],
  };

  const outShort = buildFormattedScriptBlueprint(shortScript);
  assert.match(outShort, /- Chosen Topic: How lightning forms in storm clouds/);
  assert.match(outShort, /- Clickable Title: How Lightning Really Starts #Shorts/);
  assert.match(outShort, /- 3-Second Hook:/);
  assert.match(outShort, /\[VISUAL \/ B-ROLL: Close-up of ice crystals/);
  assert.match(outShort, /\[ON-SCREEN TEXT: ICE MAKES SPARKS\]/);
  assert.match(outShort, /\[SFX \/ MUSIC: Subtle low thunder rumble\]/);
  assert.match(outShort, /- Ending & Comment Prompt:/);
  assert.match(outShort, /- Hashtags: #Shorts #Lightning #Weather/);
  assert.doesNotMatch(outShort, /Thumbnail Idea/);

  const longOut = buildFormattedScriptBlueprint({
    ...shortScript,
    video_format: 'long',
    thumbnail_idea: 'Giant yellow bolt splitting dark cloud — "SKY BATTERY"',
  });
  assert.match(longOut, /- Thumbnail Idea \(Long-Form\): Giant yellow bolt/);
  assert.match(longOut, /- 5-Second Hook:/);
});

test('validateDocumentaryScriptStructure validates 1-chapter Short-Form scripts', () => {
  const shortScenes = [1, 2, 3, 4, 5, 6, 7, 8].map((n, i) => ({
    scene_number: n,
    narration: 'Short clear line about how batteries store tiny charges.',
    visual_keyword: 'battery cell',
    camera_motion: i % 2 === 0 ? ('zoom_in' as const) : ('zoom_out' as const),
    transition: 'fade' as const,
  }));
  const res = validateDocumentaryScriptStructure(
    {
      video_format: 'short',
      video_title: 'How a Battery Actually Works #Shorts',
      youtube_description: 'Simple battery breakdown. #Shorts',
      tags: ['shorts', 'battery'],
      chapters: [{ chapter_number: 1, chapter_title: 'Short Script', scenes: shortScenes }],
    },
    'short'
  );
  assert.equal(res.valid, true);
});
