import { useEffect, useState } from 'react';
import { X } from 'lucide-react';
import type { VideoFormat } from '../types/studio.ts';

interface GenerateScriptModalProps {
  open: boolean;
  defaultNiche: string;
  onClose: () => void;
  onGenerate: (niche: string, topicAngle: string, format: VideoFormat) => Promise<void>;
}

export function GenerateScriptModal({
  open,
  defaultNiche,
  onClose,
  onGenerate,
}: GenerateScriptModalProps) {
  const [niche, setNiche] = useState(defaultNiche);
  const [topicAngle, setTopicAngle] = useState('');
  const [format, setFormat] = useState<VideoFormat>('long');
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');

  useEffect(() => {
    if (open) {
      setNiche(defaultNiche);
      setTopicAngle('');
      setFormat('long');
      setErrorMsg('');
    }
  }, [open, defaultNiche]);

  if (!open) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = niche.trim();
    if (trimmed.length < 3) {
      setErrorMsg('Enter a channel niche of at least 3 characters.');
      return;
    }
    setErrorMsg('');
    setSubmitting(true);
    try {
      await onGenerate(trimmed, topicAngle.trim(), format);
      onClose();
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : 'Gemini could not generate the script.'
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        type="button"
        aria-label="Close modal backdrop"
        onClick={onClose}
        className="fixed inset-0 bg-slate-900/45"
      />
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="generate-modal-title"
        className="relative z-10 w-full max-w-lg rounded-lg border border-slate-200 bg-white shadow-xl"
      >
        <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4">
          <h2 id="generate-modal-title" className="font-display text-base font-semibold text-slate-900">
            Generate YouTube Script
          </h2>
          <button
            type="button"
            aria-label="Close generate script dialog"
            onClick={onClose}
            className="rounded p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-900"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <form onSubmit={handleSubmit} noValidate className="p-6 space-y-5">
          <div className="space-y-1.5">
            <span className="block text-sm font-medium text-slate-900">Format</span>
            <div className="grid grid-cols-2 gap-2" role="group" aria-label="Video format">
              <button
                type="button"
                aria-pressed={format === 'long'}
                onClick={() => setFormat('long')}
                className={`rounded-md border px-3 py-2 text-left text-xs transition-colors ${
                  format === 'long'
                    ? 'border-slate-900 bg-slate-900 text-white'
                    : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                <div className="font-semibold">Long-Form</div>
                <div className={format === 'long' ? 'text-slate-300 mt-0.5' : 'text-slate-500 mt-0.5'}>
                  5 chapters · 5s hook · Thumbnail Idea
                </div>
              </button>
              <button
                type="button"
                aria-pressed={format === 'short'}
                onClick={() => setFormat('short')}
                className={`rounded-md border px-3 py-2 text-left text-xs transition-colors ${
                  format === 'short'
                    ? 'border-slate-900 bg-slate-900 text-white'
                    : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                <div className="font-semibold">Short-Form</div>
                <div className={format === 'short' ? 'text-slate-300 mt-0.5' : 'text-slate-500 mt-0.5'}>
                  45–60s · 3s hook · Loops to hook
                </div>
              </button>
            </div>
          </div>

          <p className="text-xs leading-relaxed text-slate-600">
            Locks onto one topic, explains simply with zero fluff, opens a curiosity gap, pairs every line with <span className="font-mono">[VISUAL / B-ROLL]</span>, <span className="font-mono">[ON-SCREEN TEXT]</span>, and subtle <span className="font-mono">[SFX / MUSIC]</span> cues every 3–5 seconds, and adds an ending question plus 3–5 topic hashtags.
          </p>

          <div className="space-y-1.5">
            <label htmlFor="modal-niche" className="block text-sm font-medium text-slate-900">
              Channel niche
            </label>
            <input
              id="modal-niche"
              type="text"
              value={niche}
              onChange={(e) => setNiche(e.target.value)}
              placeholder="e.g., Business, Technology & Wealth Psychology"
              className="w-full rounded-md border border-slate-300 bg-white px-3.5 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:outline-none"
            />
          </div>

          <div className="space-y-1.5">
            <label htmlFor="modal-angle" className="block text-sm font-medium text-slate-900">
              Exact topic <span className="font-normal text-slate-400">(optional)</span>
            </label>
            <input
              id="modal-angle"
              type="text"
              value={topicAngle}
              onChange={(e) => setTopicAngle(e.target.value)}
              placeholder="Leave blank to pick one fresh, focused topic automatically"
              className="w-full rounded-md border border-slate-300 bg-white px-3.5 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:outline-none"
            />
          </div>

          {errorMsg && (
            <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs text-red-800">
              {errorMsg}
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-md border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="rounded-md bg-[#B91C1C] px-4 py-2 text-sm font-medium text-white hover:bg-[#991B1B] disabled:opacity-60"
            >
              {submitting
                ? 'Generating...'
                : format === 'short'
                  ? 'Generate Short Script'
                  : 'Generate Long-Form Script'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
