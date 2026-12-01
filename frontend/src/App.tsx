import { useEffect, useState } from 'react';

interface Stats {
  total: number;
  auto_qualified: number;
  needs_review: number;
  approved: number;
  rejected: number;
}

export default function App() {
  const [stats, setStats] = useState<Stats>({
    total: 0,
    auto_qualified: 0,
    needs_review: 0,
    approved: 0,
    rejected: 0,
  });
  const [waking, setWaking] = useState(false);
  const [rawText, setRawText] = useState('');
  const [source, setSource] = useState('email');
  const [result, setResult] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const loadStats = async () => {
    const timer = window.setTimeout(() => setWaking(true), 3000);
    try {
      const res = await fetch('/api/stats');
      if (res.ok) setStats(await res.json());
    } catch {
      /* server unreachable; banner/stats stay as-is */
    } finally {
      window.clearTimeout(timer);
      setWaking(false);
    }
  };

  useEffect(() => {
    loadStats();
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setResult(null);
    try {
      const res = await fetch('/api/ingest', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source, raw_text: rawText }),
      });
      const text = await res.text();
      let pretty = text;
      try {
        pretty = JSON.stringify(JSON.parse(text), null, 2);
      } catch {
        pretty = `HTTP ${res.status}: ${text.slice(0, 500)}`;
      }
      setResult(pretty);
      if (res.ok) {
        setRawText('');
        await loadStats();
      }
    } catch (err) {
      setResult(`Network error: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="max-w-5xl mx-auto p-6 space-y-6">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 pb-4">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">Lead Intake &amp; Triage Pipeline</h1>
          <p className="text-sm text-slate-600">Open-access B2B intake, enrichment &amp; deterministic triage</p>
        </div>
        <div className="flex flex-wrap gap-2 text-xs font-semibold">
          <span className="px-3 py-1 rounded-full bg-slate-200 text-slate-800">Total: {stats.total}</span>
          <span className="px-3 py-1 rounded-full bg-emerald-100 text-emerald-800">Auto-Qualified: {stats.auto_qualified}</span>
          <span className="px-3 py-1 rounded-full bg-amber-100 text-amber-800">Needs Review: {stats.needs_review}</span>
          <span className="px-3 py-1 rounded-full bg-blue-100 text-blue-800">Approved: {stats.approved}</span>
          <span className="px-3 py-1 rounded-full bg-rose-100 text-rose-800">Rejected: {stats.rejected}</span>
        </div>
      </header>

      {waking && (
        <div className="p-3 rounded-lg bg-amber-50 border border-amber-200 text-amber-900 text-sm">
          Waking server from free-tier sleep... this can take up to a minute on the first request.
        </div>
      )}

      <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-4">
        <h2 className="text-lg font-semibold">Quick Single-Lead Intake (Day 1 Shell)</h2>
        <form onSubmit={handleSubmit} className="space-y-3">
          <div className="flex items-center gap-3">
            <label className="text-sm font-medium text-slate-700">Source</label>
            <select
              value={source}
              onChange={(e) => setSource(e.target.value)}
              className="border border-slate-300 rounded-md px-3 py-1.5 text-sm"
            >
              <option value="email">email</option>
              <option value="form">form</option>
              <option value="dm">dm</option>
              <option value="transcript">transcript</option>
            </select>
          </div>
          <textarea
            rows={4}
            value={rawText}
            onChange={(e) => setRawText(e.target.value)}
            placeholder="Paste messy lead text here..."
            className="w-full border border-slate-300 rounded-md p-3 text-sm"
            required
          />
          <button
            type="submit"
            disabled={submitting}
            className="px-4 py-2 rounded-md bg-teal-700 text-white text-sm font-medium hover:bg-teal-800 disabled:opacity-50"
          >
            {submitting ? 'Submitting...' : 'Submit Lead'}
          </button>
        </form>
        {result && (
          <pre className="bg-slate-900 text-slate-100 p-4 rounded-lg text-xs overflow-x-auto">{result}</pre>
        )}
      </section>
    </div>
  );
}
