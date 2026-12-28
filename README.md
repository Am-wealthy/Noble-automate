# DocuStream Studio — YouTube Automation Suite

Streamlined YouTube automation studio that runs **directly in GitHub Actions** with zero Modal tokens required.

## Active Pipeline Files

- **`.github/workflows/daily_video.yml`** — Runs daily (06:00 Africa/Lagos) or manually via **Actions → Daily YouTube Video → Run workflow** (`short` or `long`).
- **`pipelines/auto_youtube.py`** — Single end-to-end runner: strict Gemini scripting, verified never-stopping voiceover, videos-first media + SFX, FFmpeg rendering with burned-in captions, thumbnail creation, A/V sync gate, and private YouTube upload.
- **`pipelines/voiceover_guard.py`** — Multi-voice Edge-TTS retries, truncated-audio detection, sentence-by-sentence split recovery, independent `gTTS` fallback, caption clamping, and final audio-vs-video duration check.
- **`pipelines/open_media_fetcher.py`** — Zero-dependency videos-first media fetcher (**NASA video → Wikimedia video → Pixabay video → NASA image → Wikimedia image → Pixabay image/3D illustration**) plus SFX (**Wikimedia audio → NASA audio → optional Freesound → FFmpeg synth WAV**).

## GitHub Repository Secrets

Add these in **GitHub → Settings → Secrets and variables → Actions**:
- `GEMINI_API_KEY` *(required)*
- `YOUTUBE_TOKEN_JSON` *(required for upload; skip if using `skip_upload: true`)*
- `PIXABAY_API_KEY` *(already added — used for videos & images/3D fallback)*
- `PEXELS_API_KEY` *(optional extra video fallback)*
- `FREESOUND_API_KEY` *(optional extra SFX search)*

## Studio Scripts

- `npm run dev` — Start the Express + Vite studio server on port 3000.
- `npm run build` — Build the production frontend into `dist/`.
- `npm run lint` — Type-check with `tsc --noEmit`.
- `npm test` — Run pure-logic unit tests.
