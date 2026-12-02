import { useEffect, useRef, useState } from 'react';
import { fetchLeadDetail, LeadDetail, retryWebhook, reviewLead } from '../api/client';
import { StatusBadge } from './StatusBadge';

interface Props {
  leadId: string | null;
  onClose: () => void;
  onUpdated: () => void;
}

export function TraceDrawer({ leadId, onClose, onUpdated }: Props) {
  const [detail, setDetail] = useState<LeadDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Editable fields for NEEDS_REVIEW
  const [contactName, setContactName] = useState('');
  const [email, setEmail] = useState('');
  const [companyName, setCompanyName] = useState('');
  const [companyDomain, setCompanyDomain] = useState('');
  const [budget, setBudget] = useState('');
  const [intent, setIntent] = useState('SALES');
  const [urgency, setUrgency] = useState('MEDIUM');
  const [phone, setPhone] = useState('');
  const [jobTitle, setJobTitle] = useState('');
  const [summary, setSummary] = useState('');
  const latestIdRef = useRef<string | null>(null);

  const load = async (id: string) => {
    latestIdRef.current = id;
    setLoading(true);
    setErr(null);
    try {
      const d = await fetchLeadDetail(id);
      if (latestIdRef.current !== id) return;
      setDetail(d);
      setContactName(d.extracted.contact_name || '');
      setEmail(d.extracted.email || '');
      setCompanyName(d.extracted.company_name || '');
      setCompanyDomain(d.extracted.company_domain || '');
      setBudget(d.extracted.budget || '');
      setIntent(d.extracted.intent);
      setUrgency(d.extracted.urgency);
      setPhone(d.extracted.phone || '');
      setJobTitle(d.extracted.job_title || '');
      setSummary(d.extracted.summary || '');
    } catch (e) {
      if (latestIdRef.current !== id) return;
      setErr(e instanceof Error ? e.message : 'Failed to load lead');
    } finally {
      if (latestIdRef.current === id) setLoading(false);
    }
  };

  useEffect(() => {
    if (leadId) {
      setActionMsg(null);
      load(leadId);
    } else {
      latestIdRef.current = null;
      setDetail(null);
    }
  }, [leadId]);

  useEffect(() => {
    if (!leadId) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [leadId, onClose]);

  if (!leadId) return null;

  const handleReview = async (nextStatus: 'APPROVED' | 'REJECTED') => {
    if (!detail) return;
    setBusy(true);
    setActionMsg(null);
    try {
      await reviewLead(detail.lead_id, {
        status: nextStatus,
        contact_name: contactName || null,
        email: email || null,
        company_name: companyName || null,
        company_domain: companyDomain || null,
        budget: budget || null,
        intent,
        urgency,
        phone: phone || null,
        job_title: jobTitle || null,
        summary,
      });
      setActionMsg(`Lead marked ${nextStatus}.`);
      await load(detail.lead_id);
      onUpdated();
    } catch (e) {
      setActionMsg(e instanceof Error ? e.message : 'Action failed');
    } finally {
      setBusy(false);
    }
  };

  const handleRetry = async () => {
    if (!detail) return;
    setBusy(true);
    setActionMsg(null);
    try {
      const res = await retryWebhook(detail.lead_id);
      setActionMsg(res.succeeded ? 'Webhook delivered!' : `Webhook retry failed: ${res.error || 'unknown error'}`);
      await load(detail.lead_id);
      onUpdated();
    } catch (e) {
      setActionMsg(e instanceof Error ? e.message : 'Retry failed');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-slate-900/40" onClick={onClose}>
      <div className="w-full max-w-2xl bg-white h-full overflow-y-auto shadow-2xl p-6 space-y-5" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between border-b border-slate-200 pb-3">
          <div>
            <h3 className="text-lg font-bold text-slate-900">Lead Execution Trace</h3>
            <p className="text-xs font-mono text-slate-500">{leadId}</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="px-3 py-1 rounded border border-slate-300 text-sm hover:bg-slate-100"
          >
            Close
          </button>
        </div>

        {loading && <p className="text-sm text-slate-500">Loading trace details...</p>}
        {err && <p className="text-sm text-rose-700">{err}</p>}
        {actionMsg && (
          <div className="p-2.5 rounded bg-slate-100 text-slate-800 text-xs font-medium">{actionMsg}</div>
        )}

        {detail && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge value={detail.status} />
              <StatusBadge value={detail.webhook_state} />
              <span className="text-xs text-slate-500">Source: {detail.source}</span>
              {(detail.status === 'AUTO_QUALIFIED' || detail.status === 'APPROVED') && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={handleRetry}
                  className="ml-auto px-3 py-1 rounded bg-slate-800 text-white text-xs font-medium hover:bg-slate-900 disabled:opacity-50"
                >
                  Retry Webhook
                </button>
              )}
            </div>

            <div>
              <h4 className="text-xs font-bold uppercase text-slate-500 mb-1">Routing Reason</h4>
              <p className="text-sm bg-slate-50 border border-slate-200 rounded p-3 text-slate-800">
                {detail.routing_reason}
              </p>
            </div>

            <div>
              <h4 className="text-xs font-bold uppercase text-slate-500 mb-1">Raw Input</h4>
              <pre className="text-xs bg-slate-50 border border-slate-200 rounded p-3 whitespace-pre-wrap break-words text-slate-800">
                {detail.raw_text}
              </pre>
            </div>

            {detail.status === 'NEEDS_REVIEW' && (
              <div className="border border-amber-200 bg-amber-50/50 rounded-lg p-4 space-y-3">
                <h4 className="text-sm font-bold text-amber-900">Human Review &amp; Field Corrections</h4>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs">
                  <label className="block">
                    <span className="font-semibold text-slate-700">Contact Name</span>
                    <input value={contactName} onChange={(e) => setContactName(e.target.value)} className="mt-1 w-full border border-slate-300 rounded px-2 py-1 bg-white" />
                  </label>
                  <label className="block">
                    <span className="font-semibold text-slate-700">Email</span>
                    <input value={email} onChange={(e) => setEmail(e.target.value)} className="mt-1 w-full border border-slate-300 rounded px-2 py-1 bg-white" />
                  </label>
                  <label className="block">
                    <span className="font-semibold text-slate-700">Company Name</span>
                    <input value={companyName} onChange={(e) => setCompanyName(e.target.value)} className="mt-1 w-full border border-slate-300 rounded px-2 py-1 bg-white" />
                  </label>
                  <label className="block">
                    <span className="font-semibold text-slate-700">Company Domain</span>
                    <input value={companyDomain} onChange={(e) => setCompanyDomain(e.target.value)} className="mt-1 w-full border border-slate-300 rounded px-2 py-1 bg-white" />
                  </label>
                  <label className="block">
                    <span className="font-semibold text-slate-700">Budget</span>
                    <input value={budget} onChange={(e) => setBudget(e.target.value)} className="mt-1 w-full border border-slate-300 rounded px-2 py-1 bg-white" />
                  </label>
                  <label className="block">
                    <span className="font-semibold text-slate-700">Phone</span>
                    <input value={phone} onChange={(e) => setPhone(e.target.value)} className="mt-1 w-full border border-slate-300 rounded px-2 py-1 bg-white" />
                  </label>
                  <label className="block">
                    <span className="font-semibold text-slate-700">Job Title</span>
                    <input value={jobTitle} onChange={(e) => setJobTitle(e.target.value)} className="mt-1 w-full border border-slate-300 rounded px-2 py-1 bg-white" />
                  </label>
                  <label className="block">
                    <span className="font-semibold text-slate-700">Intent / Urgency</span>
                    <div className="mt-1 flex gap-1.5">
                      <select value={intent} onChange={(e) => setIntent(e.target.value)} className="border border-slate-300 rounded px-2 py-1 bg-white flex-1">
                        <option value="SALES">SALES</option>
                        <option value="PARTNERSHIP">PARTNERSHIP</option>
                        <option value="SUPPORT">SUPPORT</option>
                        <option value="SPAM">SPAM</option>
                        <option value="UNKNOWN">UNKNOWN</option>
                      </select>
                      <select value={urgency} onChange={(e) => setUrgency(e.target.value)} className="border border-slate-300 rounded px-2 py-1 bg-white">
                        <option value="HIGH">HIGH</option>
                        <option value="MEDIUM">MEDIUM</option>
                        <option value="LOW">LOW</option>
                      </select>
                    </div>
                  </label>
                </div>
                <label className="block text-xs">
                  <span className="font-semibold text-slate-700">Summary</span>
                  <input value={summary} onChange={(e) => setSummary(e.target.value)} className="mt-1 w-full border border-slate-300 rounded px-2 py-1 bg-white" />
                </label>
                <div className="flex gap-2 pt-1">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleReview('APPROVED')}
                    className="px-4 py-1.5 rounded bg-emerald-700 text-white text-xs font-semibold hover:bg-emerald-800 disabled:opacity-50"
                  >
                    Approve &amp; Send Webhook
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleReview('REJECTED')}
                    className="px-4 py-1.5 rounded bg-rose-700 text-white text-xs font-semibold hover:bg-rose-800 disabled:opacity-50"
                  >
                    Reject
                  </button>
                </div>
              </div>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <h4 className="text-xs font-bold uppercase text-slate-500 mb-1">Extracted JSON</h4>
                <pre className="text-xs bg-slate-900 text-slate-100 rounded p-3 overflow-x-auto">
                  {JSON.stringify(detail.extracted, null, 2)}
                </pre>
              </div>
              <div>
                <h4 className="text-xs font-bold uppercase text-slate-500 mb-1">Enrichment Result</h4>
                <pre className="text-xs bg-slate-900 text-slate-100 rounded p-3 overflow-x-auto">
                  {JSON.stringify(detail.enrichment, null, 2)}
                </pre>
              </div>
            </div>

            <div>
              <h4 className="text-xs font-bold uppercase text-slate-500 mb-2">Pipeline Audit Trace</h4>
              <div className="space-y-2">
                {detail.traces.map((t) => (
                  <div key={t.id} className="border border-slate-200 rounded p-2.5 text-xs">
                    <div className="flex items-center justify-between font-semibold text-slate-800">
                      <span>{t.stage} ({t.status})</span>
                      <span className="text-slate-500">{t.duration_ms}ms &bull; {new Date(t.created_at).toLocaleTimeString()}</span>
                    </div>
                    <pre className="mt-1 text-[11px] text-slate-600 whitespace-pre-wrap break-words">
                      {JSON.stringify(t.payload, null, 2)}
                    </pre>
                  </div>
                ))}
              </div>
            </div>

            {detail.webhook_deliveries.length > 0 && (
              <div>
                <h4 className="text-xs font-bold uppercase text-slate-500 mb-2">Webhook Delivery Attempts</h4>
                <div className="space-y-1.5">
                  {detail.webhook_deliveries.map((d) => (
                    <div key={d.id} className="border border-slate-200 rounded p-2 text-xs flex flex-wrap justify-between gap-2">
                      <span>
                        <strong>#{d.attempt_number}</strong> ({d.trigger}) &rarr; HTTP {d.http_status ?? 'ERR'} {d.succeeded ? 'OK' : d.error_message || 'FAILED'}
                      </span>
                      <span className="text-slate-500">{new Date(d.created_at).toLocaleString()}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
