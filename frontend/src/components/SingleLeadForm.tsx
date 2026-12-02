import { useState } from 'react';
import { ingestLead, LeadItem } from '../api/client';
import { StatusBadge } from './StatusBadge';

const SAMPLE_PRESETS = [
  {
    label: 'Sample 1: FreightPulse (Messy Legitimate)',
    source: 'email',
    text: 'fwd: hi!! got your contact from a friend. we run a 40-person logistics startup called FreightPulse (freightpulse.com) and our ops team is drowning in manual whatsapp orders. can we hop on a call this week? need to fix this before Q1. - Neha, neha@freightpulse.com',
  },
  {
    label: 'Sample 2: Free Email (Needs Review)',
    source: 'email',
    text: 'hey do u guys build custom ai agents? we might need one for our clinic soon, let me know pricing. reach me at doc.rahul99@gmail.com',
  },
  {
    label: 'Sample 3: Promotional Spam',
    source: 'form',
    text: 'BUY CHEAP FOLLOWERS NOW CLICK HERE!!!',
  },
];

export function SingleLeadForm({ onCreated }: { onCreated: () => void }) {
  const [source, setSource] = useState('email');
  const [rawText, setRawText] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<LeadItem | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const data = await ingestLead(source, rawText);
      setResult(data);
      onCreated();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Submission failed');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold text-slate-900">Single-Lead Intake</h2>
        <div className="flex flex-wrap gap-2">
          {SAMPLE_PRESETS.map((preset) => (
            <button
              key={preset.label}
              type="button"
              onClick={() => {
                setSource(preset.source);
                setRawText(preset.text);
                setError(null);
              }}
              className="px-2.5 py-1 rounded-md bg-slate-100 hover:bg-slate-200 text-slate-700 text-xs font-medium transition"
            >
              {preset.label}
            </button>
          ))}
        </div>
      </div>

      <form onSubmit={handleSubmit} className="space-y-3">
        <div className="flex items-center gap-3">
          <label className="text-sm font-medium text-slate-700">Channel</label>
          <select
            value={source}
            onChange={(e) => setSource(e.target.value)}
            className="border border-slate-300 rounded-md px-3 py-1.5 text-sm bg-white"
          >
            <option value="email">email</option>
            <option value="form">form</option>
            <option value="dm">dm</option>
            <option value="transcript">transcript</option>
          </select>
        </div>

        <textarea
          rows={3}
          value={rawText}
          onChange={(e) => setRawText(e.target.value)}
          placeholder="Paste unstructured email, contact form, DM, or transcript text..."
          className="w-full border border-slate-300 rounded-md p-3 text-sm"
          required
        />

        <div className="flex items-center gap-3">
          <button
            type="submit"
            disabled={submitting}
            className="px-4 py-2 rounded-md bg-teal-700 text-white text-sm font-medium hover:bg-teal-800 disabled:opacity-50"
          >
            {submitting ? 'Running Pipeline...' : 'Submit & Triage Lead'}
          </button>
          {error && <span className="text-sm text-rose-700 font-medium">{error}</span>}
        </div>
      </form>

      {result && (
        <div className="rounded-lg border border-slate-200 bg-slate-50 p-4 space-y-2 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <StatusBadge value={result.status} />
              {result.is_duplicate && (
                <span className="px-2 py-0.5 text-xs font-semibold rounded bg-purple-100 text-purple-800">
                  DUPLICATE (Cached)
                </span>
              )}
              <span className="text-xs text-slate-500">
                {result.extracted.intent} &bull; {result.extracted.urgency} &bull; conf {result.extracted.confidence_score.toFixed(2)}
              </span>
            </div>
            <span className="text-xs text-slate-500 font-mono">{result.lead_id}</span>
          </div>
          <p className="text-slate-800">{result.routing_reason}</p>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs text-slate-700 pt-1">
            <div><span className="font-semibold">Contact:</span> {result.extracted.contact_name || '—'}</div>
            <div><span className="font-semibold">Email:</span> {result.extracted.email || '—'}</div>
            <div><span className="font-semibold">Company:</span> {result.extracted.company_name || '—'}</div>
            <div><span className="font-semibold">Domain:</span> {result.extracted.company_domain || '—'}</div>
            <div><span className="font-semibold">Domain Valid:</span> {String(result.enrichment.domain_valid)}</div>
            <div><span className="font-semibold">Free Email:</span> {String(result.enrichment.is_free_email)}</div>
            <div><span className="font-semibold">Website Live:</span> {String(result.enrichment.website_live)} ({result.enrichment.website_status_code ?? '—'})</div>
            <div><span className="font-semibold">Budget:</span> {result.extracted.budget || '—'}</div>
          </div>
        </div>
      )}
    </section>
  );
}
