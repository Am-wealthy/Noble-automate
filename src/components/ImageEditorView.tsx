import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ArrowRight,
  Download,
  ImagePlus,
  Layers,
  Loader2,
  RotateCcw,
  Save,
  Sparkles,
  Upload,
} from 'lucide-react';

interface SavedThumbnail {
  name: string;
  url: string;
  bytes: number;
}

interface EditStep {
  id: string;
  label: string;
  prompt: string;
  model: string;
  dataUrl?: string;
  thumbnailName?: string;
  previewUrl: string;
}

const MODEL_OPTIONS = [
  { id: 'kontext', label: 'Kontext (Best for keeping everything else unchanged)' },
  { id: 'nanobanana', label: 'NanoBanana (Fast multi-edit)' },
  { id: 'nanobanana-pro', label: 'NanoBanana Pro (High detail)' },
  { id: 'gptimage', label: 'GPT Image (Natural additions)' },
  { id: 'gptimage-large', label: 'GPT Image Large (Highest detail)' },
] as const;

export function ImageEditorView() {
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [thumbnails, setThumbnails] = useState<SavedThumbnail[]>([]);
  const [steps, setSteps] = useState<EditStep[]>([]);
  const [activeIndex, setActiveIndex] = useState<number>(-1);
  const [prompt, setPrompt] = useState('');
  const [model, setModel] = useState<string>('kontext');
  const [strictPreserve, setStrictPreserve] = useState(true);
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const loadMeta = useCallback(async () => {
    try {
      const [statusRes, thumbsRes] = await Promise.all([
        fetch('/api/pollinations/status'),
        fetch('/api/pollinations/thumbnails'),
      ]);
      if (statusRes.ok) {
        const s = (await statusRes.json()) as { configured: boolean };
        setConfigured(s.configured);
      }
      if (thumbsRes.ok) {
        const t = (await thumbsRes.json()) as { thumbnails: SavedThumbnail[] };
        setThumbnails(t.thumbnails || []);
        if (t.thumbnails?.length && steps.length === 0) {
          const first = t.thumbnails[0];
          setSteps([
            {
              id: 'base-0',
              label: 'Original',
              prompt: first.name,
              model: 'original',
              thumbnailName: first.name,
              previewUrl: first.url,
            },
          ]);
          setActiveIndex(0);
        }
      }
    } catch {
      setError('Could not load saved images from the server.');
    }
  }, [steps.length]);

  useEffect(() => {
    void loadMeta();
  }, [loadMeta]);

  const activeStep = activeIndex >= 0 ? steps[activeIndex] : null;
  const previousStep = activeIndex > 0 ? steps[activeIndex - 1] : null;

  const handleSelectThumbnail = (thumb: SavedThumbnail) => {
    setError('');
    setNotice('');
    setSteps([
      {
        id: `base-${Date.now()}`,
        label: 'Original',
        prompt: thumb.name,
        model: 'original',
        thumbnailName: thumb.name,
        previewUrl: thumb.url,
      },
    ]);
    setActiveIndex(0);
  };

  const handleFileUpload = (file: File | undefined) => {
    if (!file) return;
    if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) {
      setError('Choose a PNG, JPEG, or WEBP image.');
      return;
    }
    if (file.size > 8 * 1024 * 1024) {
      setError('Image must be 8 MB or smaller.');
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = typeof reader.result === 'string' ? reader.result : '';
      if (!dataUrl) return;
      setError('');
      setNotice('');
      setSteps([
        {
          id: `upload-${Date.now()}`,
          label: 'Original',
          prompt: file.name,
          model: 'original',
          dataUrl,
          previewUrl: dataUrl,
        },
      ]);
      setActiveIndex(0);
    };
    reader.readAsDataURL(file);
  };

  const handleApplyEdit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeStep) {
      setError('Pick one of your saved images or upload one first.');
      return;
    }
    const cleanPrompt = prompt.trim();
    if (!cleanPrompt) {
      setError('Describe what to add or change in this image.');
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const body: Record<string, unknown> = {
        prompt: cleanPrompt,
        model,
        strictPreserve,
      };
      if (activeStep.dataUrl) {
        body.imageBase64 = activeStep.dataUrl;
      } else if (activeStep.thumbnailName) {
        body.thumbnailName = activeStep.thumbnailName;
      }
      const res = await fetch('/api/pollinations/edit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = (await res.json()) as {
        error?: string;
        dataUrl?: string;
        model?: string;
        elapsedMs?: number;
      };
      if (!res.ok || !data.dataUrl) {
        throw new Error(data.error || 'Pollinations edit failed.');
      }
      const baseChain = steps.slice(0, activeIndex + 1);
      const nextStep: EditStep = {
        id: `edit-${Date.now()}`,
        label: `Edit ${baseChain.length}`,
        prompt: cleanPrompt,
        model: data.model || model,
        dataUrl: data.dataUrl,
        previewUrl: data.dataUrl,
      };
      setSteps([...baseChain, nextStep]);
      setActiveIndex(baseChain.length);
      setPrompt('');
      setNotice(
        `Done in ${((data.elapsedMs || 0) / 1000).toFixed(1)}s. This result is now your active base — type another prompt to add the next thing.`
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to apply edit.');
    } finally {
      setBusy(false);
    }
  };

  const handleSaveToThumbnails = async () => {
    if (!activeStep?.dataUrl) return;
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const res = await fetch('/api/pollinations/save-thumbnail', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          imageBase64: activeStep.dataUrl,
          label: activeStep.prompt,
        }),
      });
      const data = (await res.json()) as { error?: string; thumbnail?: SavedThumbnail };
      if (!res.ok || !data.thumbnail) {
        throw new Error(data.error || 'Failed to save thumbnail.');
      }
      setThumbnails((prev) =>
        prev.some((t) => t.name === data.thumbnail!.name) ? prev : [...prev, data.thumbnail!]
      );
      setNotice(`Saved as a new thumbnail file: ${data.thumbnail.name} (original kept untouched).`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save to thumbnails.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-end sm:justify-between gap-3">
        <div>
          <h1 className="font-display text-2xl font-bold tracking-tight text-slate-900">
            Iterative Image Editor
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Start from any of your saved images, add one change at a time, and keep everything else locked in place.
          </p>
        </div>
        <button
          type="button"
          onClick={() => fileInputRef.current?.click()}
          className="inline-flex items-center gap-2 rounded-md border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 whitespace-nowrap shrink-0"
        >
          <Upload className="h-4 w-4 text-slate-500" aria-hidden="true" />
          Upload Custom Image
        </button>
        <input
          ref={fileInputRef}
          type="file"
          accept="image/png,image/jpeg,image/webp"
          className="hidden"
          onChange={(e) => {
            handleFileUpload(e.target.files?.[0]);
            e.target.value = '';
          }}
        />
      </div>

      {configured === false && (
        <div
          role="status"
          className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900"
        >
          <strong>Setup needed:</strong> Add <code className="font-mono text-xs bg-amber-100 px-1.5 py-0.5 rounded">POLLINATIONS_API_KEY</code> to your server secrets/environment variables to run edits (your key is kept strictly server-side and never written into code).
        </div>
      )}

      {error && (
        <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-900">
          {error}
        </div>
      )}

      {notice && (
        <div role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900">
          {notice}
        </div>
      )}

      <section className="rounded-lg border border-slate-200 bg-white p-5 space-y-4">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
            <ImagePlus className="h-4 w-4 text-[#B91C1C]" aria-hidden="true" />
            1. Pick a Starting Image ({thumbnails.length} saved)
          </h2>
          {steps.length > 1 && (
            <button
              type="button"
              onClick={() => setActiveIndex(0)}
              className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-600 hover:text-slate-900"
            >
              <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
              Reset to Original
            </button>
          )}
        </div>

        <div className="grid grid-cols-4 sm:grid-cols-6 md:grid-cols-8 lg:grid-cols-11 gap-2">
          {thumbnails.map((thumb) => {
            const isSelected = steps[0]?.thumbnailName === thumb.name;
            return (
              <button
                key={thumb.name}
                type="button"
                title={thumb.name}
                onClick={() => handleSelectThumbnail(thumb)}
                className={`group relative overflow-hidden rounded-md border transition-all aspect-[9/16] bg-slate-100 ${
                  isSelected
                    ? 'border-[#B91C1C] ring-2 ring-[#B91C1C]/30'
                    : 'border-slate-200 hover:border-slate-400'
                }`}
              >
                <img
                  src={thumb.url}
                  alt={thumb.name}
                  className="h-full w-full object-cover"
                  loading="lazy"
                />
              </button>
            );
          })}
        </div>
      </section>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
        <section className="lg:col-span-5 rounded-lg border border-slate-200 bg-white p-5 space-y-4">
          <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-[#B91C1C]" aria-hidden="true" />
            2. Add Your Next Change
          </h2>

          <form onSubmit={(e) => void handleApplyEdit(e)} className="space-y-4">
            <div>
              <label htmlFor="pollinations-prompt" className="block text-xs font-medium text-slate-700 mb-1.5">
                What should be added or changed? (Step {activeIndex + 1})
              </label>
              <textarea
                id="pollinations-prompt"
                rows={4}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                placeholder="Example: Add a glowing golden crown resting on top, without changing anything else."
                className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-[#B91C1C] focus:outline-none focus:ring-2 focus:ring-[#B91C1C]/20"
              />
            </div>

            <div>
              <label htmlFor="pollinations-model" className="block text-xs font-medium text-slate-700 mb-1.5">
                Editing Model
              </label>
              <select
                id="pollinations-model"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-[#B91C1C] focus:outline-none focus:ring-2 focus:ring-[#B91C1C]/20"
              >
                {MODEL_OPTIONS.map((opt) => (
                  <option key={opt.id} value={opt.id}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            <label className="flex items-start gap-2.5 text-xs text-slate-700 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={strictPreserve}
                onChange={(e) => setStrictPreserve(e.target.checked)}
                className="mt-0.5 rounded border-slate-300 text-[#B91C1C] focus:ring-[#B91C1C]"
              />
              <span>
                <strong>Lock everything else unchanged</strong> — wraps your prompt so existing objects, colors, lighting, and background stay identical.
              </span>
            </label>

            <button
              type="submit"
              disabled={busy || !activeStep}
              className="w-full inline-flex items-center justify-center gap-2 rounded-md bg-[#B91C1C] px-4 py-2.5 text-sm font-medium text-white hover:bg-[#991B1B] disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
            >
              {busy ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  Applying Edit with Pollinations…
                </>
              ) : (
                <>
                  <Sparkles className="h-4 w-4" aria-hidden="true" />
                  Apply Edit to Current Image
                </>
              )}
            </button>
          </form>

          {activeStep?.dataUrl && (
            <div className="pt-3 border-t border-slate-200 flex flex-wrap gap-2">
              <a
                href={activeStep.dataUrl}
                download={`pollinations_${activeStep.label.toLowerCase().replace(/\s+/g, '_')}.png`}
                className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-800 hover:bg-slate-50"
              >
                <Download className="h-3.5 w-3.5" aria-hidden="true" />
                Download
              </a>
              <button
                type="button"
                disabled={saving}
                onClick={() => void handleSaveToThumbnails()}
                className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50"
              >
                {saving ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                ) : (
                  <Save className="h-3.5 w-3.5" aria-hidden="true" />
                )}
                Save Copy to Thumbnails
              </button>
            </div>
          )}
        </section>

        <section className="lg:col-span-7 rounded-lg border border-slate-200 bg-white p-5 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
              <Layers className="h-4 w-4 text-[#B91C1C]" aria-hidden="true" />
              Preview & Edit Chain
            </h2>
            {activeStep && (
              <span className="font-mono text-xs text-slate-500">
                Active Base: {activeStep.label}
              </span>
            )}
          </div>

          {!activeStep ? (
            <div className="rounded-md border border-dashed border-slate-300 py-16 text-center text-sm text-slate-500">
              Select a saved image above or upload one to start editing.
            </div>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 items-start">
              {previousStep && (
                <div className="space-y-1.5">
                  <div className="text-xs font-medium text-slate-500 flex items-center gap-1.5">
                    <span>Before ({previousStep.label})</span>
                    <ArrowRight className="h-3 w-3" aria-hidden="true" />
                  </div>
                  <div className="overflow-hidden rounded-md border border-slate-200 bg-slate-950 flex items-center justify-center">
                    <img
                      src={previousStep.previewUrl}
                      alt={previousStep.label}
                      className="max-h-[420px] w-full object-contain"
                    />
                  </div>
                </div>
              )}

              <div className={`space-y-1.5 ${previousStep ? '' : 'sm:col-span-2'}`}>
                <div className="text-xs font-medium text-slate-900">
                  Current Active Base ({activeStep.label})
                </div>
                <div className="overflow-hidden rounded-md border border-slate-200 bg-slate-950 flex items-center justify-center">
                  <img
                    src={activeStep.previewUrl}
                    alt={activeStep.label}
                    className="max-h-[420px] w-full object-contain"
                  />
                </div>
              </div>
            </div>
          )}

          {steps.length > 0 && (
            <div className="pt-3 border-t border-slate-200 space-y-2">
              <div className="text-xs font-medium text-slate-500">
                Click any step to branch or continue editing from that version:
              </div>
              <div className="flex gap-2 overflow-x-auto pb-1">
                {steps.map((step, i) => {
                  const isActive = i === activeIndex;
                  return (
                    <button
                      key={step.id}
                      type="button"
                      onClick={() => setActiveIndex(i)}
                      className={`shrink-0 w-20 rounded-md border p-1 text-left transition-all ${
                        isActive
                          ? 'border-[#B91C1C] bg-red-50/40 ring-1 ring-[#B91C1C]/30'
                          : 'border-slate-200 bg-white hover:border-slate-400'
                      }`}
                    >
                      <div className="aspect-[9/16] overflow-hidden rounded bg-slate-100">
                        <img
                          src={step.previewUrl}
                          alt={step.label}
                          className="h-full w-full object-cover"
                        />
                      </div>
                      <div className="mt-1 truncate text-[11px] font-medium text-slate-800">
                        {step.label}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
