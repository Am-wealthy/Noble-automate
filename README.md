# DocuStream Studio — YouTube Automation Suite

Unified workspace for YouTube documentary scripting, storyboard pacing, GitHub Actions remote control, Remotion 9:16 Shorts rendering, and Modal GPU video pipelines.

## Directory Structure

```text
.
├── server.ts                  # Express API + Vite dev middleware entry point
├── server/                    # Backend modules
│   ├── cloudflareFlux.ts      # Cloudflare Workers AI FLUX image helper
│   ├── githubControl.ts       # GitHub state sync & workflow dispatch
│   └── seedData.ts            # Sample documentary scripts & dry-run job
├── src/                       # React + Tailwind Studio UI
│   ├── App.tsx                # Main studio shell & tab routing
│   ├── main.tsx               # React entry point
│   ├── index.css              # Tailwind v4 theme & typography
│   ├── assets/images/         # Bundled documentary cover artwork
│   ├── components/            # Overview, Remote Control, Script Studio, Pipeline, Architecture
│   ├── types/studio.ts        # Shared TypeScript interfaces
│   └── utils/                 # Pure pacing/state helpers & unit tests
├── public/
│   └── assets/aistudio/       # Background music MP3 tracks
├── pipelines/                 # Standalone cloud renderers
│   ├── render.py              # Modal T4 Shorts renderer & uploader
│   ├── shorts_modal.py        # Modal SDXL-Turbo + SVD 3D Shorts pipeline
│   ├── shorts_best_modal.py   # Modal Blender voxel cutaway Shorts pipeline
│   └── render_colab.ipynb     # Google Colab GPU notebook (uses remotion_shorts/)
├── remotion/                  # BlokwiseShort 1080x1920 Remotion sub-project
├── remotion_shorts/           # MapShort / ShortMain 1080x1920 Remotion sub-project
├── index.html                 # Studio HTML entry point
├── metadata.json              # App metadata
├── package.json               # Root scripts & dependencies
├── tsconfig.json              # TypeScript configuration
├── vite.config.ts             # Vite build configuration
└── vercel.json                # Deployment routing config
```

## Scripts

- `npm run dev` — Start the Express + Vite studio server on port 3000.
- `npm run build` — Build the production frontend into `dist/`.
- `npm run start` — Serve the production build via `server.ts`.
- `npm run lint` — Type-check the studio app (`tsc --noEmit`).
- `npm test` — Run unit tests (`src/utils/studioLogic.test.ts` and `src/utils/githubState.test.ts`).

## Standalone Pipelines

- **Modal Shorts**: `modal run pipelines/render.py --dry-run`
- **Modal 3D SDXL/SVD Shorts**: `modal run pipelines/shorts_modal.py --dry-run`
- **Modal Voxel Cutaway Shorts**: `modal run pipelines/shorts_best_modal.py`
- **Remotion Shorts**: Run `npm install && npm run start` inside `remotion/` or `remotion_shorts/`.
