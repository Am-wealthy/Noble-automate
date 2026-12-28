import { useState, type FormEvent } from 'react';
import { Check, Copy, ExternalLink, Film, Image as ImageIcon, Search, Volume2 } from 'lucide-react';
import type { OpenMediaItem } from '../utils/openMedia.ts';

export function OpenMediaFinder() {
  const [query, setQuery] = useState('Apollo 11 rocket launch');
  const [kind, setKind] = useState<'visual' | 'sfx' | 'all'>('visual');
  const [items, setItems] = useState<OpenMediaItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [searchedQuery, setSearchedQuery] = useState('');
  const [error, setError] = useState('');
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const handleSearch = async (e?: FormEvent) => {
    e?.preventDefault();
    const trimmed = query.trim();
    if (!trimmed) {
      setError('Enter a topic or sound effect name.');
      return;
    }
    setError('');
    setLoading(true);
    try {
      const resp = await fetch(
        `/api/media/search?q=${encodeURIComponent(trimmed)}&kind=${encodeURIComponent(kind)}`
      );
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(data.error || 'Could not search Wikimedia Commons and NASA.');
      }
      setItems(Array.isArray(data.items) ? data.items : []);
      setSearchedQuery(trimmed);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Search failed.');
      setItems([]);
    } finally {
      setLoading(false);
    }
  };

  const handleCopyUrl = async (item: OpenMediaItem) => {
    try {
      await navigator.clipboard.writeText(item.url);
      setCopiedId(item.id);
      window.setTimeout(() => setCopiedId((prev) => (prev === item.id ? null : prev)), 1600);
    } catch {
      setError('Clipboard access was denied.');
    }
  };

  return (
    <section className="space-y-3">
      <div>
        <h2 className="font-display text-lg font-semibold text-slate-900">
          Wikimedia &amp; NASA Media Finder (Videos First)
        </h2>
        <p className="text-xs text-slate-500 mt-0.5">
          Pulls videos first, then images/3D renders, plus short sound effects from NASA, Wikimedia Commons, and Pixabay (when <span className="font-mono">PIXABAY_API_KEY</span> is set).
        </p>
      </div>

      <div className="rounded-lg border border-slate-200 bg-white p-5 space-y-5">
        <form onSubmit={handleSearch} className="flex flex-col gap-3 lg:flex-row lg:items-center">
          <div className="relative flex-1">
            <label htmlFor="open-media-query" className="sr-only">
              Search Wikimedia Commons and NASA
            </label>
            <input
              id="open-media-query"
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="e.g., Apollo 11 launch, volcano eruption, whoosh"
              className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
            />
          </div>

          <div className="flex items-center gap-2 border-b border-slate-200 lg:border-b-0">
            {(
              [
                { id: 'visual', label: 'Videos + Images' },
                { id: 'sfx', label: 'Sound Effects' },
                { id: 'all', label: 'All' },
              ] as const
            ).map((opt) => {
              const active = kind === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setKind(opt.id)}
                  className={`rounded-md px-3 py-2 text-xs font-medium whitespace-nowrap transition-colors ${
                    active
                      ? 'bg-slate-900 text-white'
                      : 'border border-slate-200 bg-white text-slate-600 hover:bg-slate-50 hover:text-slate-900'
                  }`}
                >
                  {opt.label}
                </button>
              );
            })}
          </div>

          <button
            type="submit"
            disabled={loading}
            className="inline-flex items-center justify-center gap-1.5 rounded-md bg-[#B91C1C] px-4 py-2 text-xs font-semibold text-white hover:bg-[#991B1B] disabled:opacity-60 whitespace-nowrap"
          >
            <Search className="h-3.5 w-3.5" aria-hidden="true" />
            {loading ? 'Searching...' : 'Search Media'}
          </button>
        </form>

        {error && (
          <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
            {error}
          </div>
        )}

        {items.length > 0 && (
          <div className="space-y-3">
            <div className="flex items-center justify-between text-xs text-slate-500">
              <span>
                {items.length} results for <span className="font-medium text-slate-800">"{searchedQuery}"</span> (ordered: NASA video → Wikimedia video → Pixabay video → images)
              </span>
            </div>
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              {items.map((item) => (
                <article
                  key={item.id}
                  className="flex flex-col overflow-hidden rounded-md border border-slate-200 bg-slate-50/40"
                >
                  <div className="relative aspect-video bg-slate-950 flex items-center justify-center overflow-hidden">
                    {item.mediaType === 'video' ? (
                      <video
                        src={item.url}
                        poster={item.thumbnailUrl || undefined}
                        controls
                        preload="metadata"
                        className="h-full w-full object-cover"
                      />
                    ) : item.mediaType === 'image' ? (
                      <img
                        src={item.thumbnailUrl || item.url}
                        alt={item.title}
                        loading="lazy"
                        className="h-full w-full object-cover"
                      />
                    ) : (
                      <div className="w-full px-4 space-y-2 text-center">
                        <Volume2 className="h-6 w-6 text-slate-300 mx-auto" aria-hidden="true" />
                        <audio src={item.url} controls preload="none" className="w-full h-9" />
                      </div>
                    )}
                  </div>

                  <div className="flex flex-1 flex-col justify-between gap-2.5 p-3">
                    <div className="space-y-1">
                      <div className="flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-wide text-slate-500">
                        {item.mediaType === 'video' ? (
                          <Film className="h-3 w-3 text-[#B91C1C]" aria-hidden="true" />
                        ) : item.mediaType === 'image' ? (
                          <ImageIcon className="h-3 w-3 text-slate-600" aria-hidden="true" />
                        ) : (
                          <Volume2 className="h-3 w-3 text-emerald-700" aria-hidden="true" />
                        )}
                        <span>{item.source}</span>
                        <span aria-hidden="true">·</span>
                        <span>{item.mediaType}</span>
                        {item.durationSec ? (
                          <>
                            <span aria-hidden="true">·</span>
                            <span>{item.durationSec}s</span>
                          </>
                        ) : null}
                      </div>
                      <h3 className="text-xs font-semibold text-slate-900 line-clamp-2">
                        {item.title}
                      </h3>
                      <p className="text-[11px] text-slate-500 truncate">{item.license}</p>
                    </div>

                    <div className="flex items-center gap-2 pt-1">
                      <button
                        type="button"
                        onClick={() => handleCopyUrl(item)}
                        className="inline-flex flex-1 items-center justify-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                      >
                        {copiedId === item.id ? (
                          <>
                            <Check className="h-3 w-3 text-emerald-700" aria-hidden="true" />
                            Copied
                          </>
                        ) : (
                          <>
                            <Copy className="h-3 w-3" aria-hidden="true" />
                            Copy URL
                          </>
                        )}
                      </button>
                      <a
                        href={item.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center justify-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                      >
                        <ExternalLink className="h-3 w-3" aria-hidden="true" />
                        Open
                      </a>
                    </div>
                  </div>
                </article>
              ))}
            </div>
          </div>
        )}

        {!loading && searchedQuery && items.length === 0 && !error && (
          <p className="text-xs text-slate-500">
            No matching media found on Wikimedia Commons or NASA for "{searchedQuery}". Try broader keywords (e.g., "rocket launch" or "thunder").
          </p>
        )}
      </div>
    </section>
  );
}
