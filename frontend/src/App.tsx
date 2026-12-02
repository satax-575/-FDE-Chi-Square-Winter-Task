import { useCallback, useEffect, useState } from 'react';
import { fetchLeads, fetchStats, LeadItem, Stats } from './api/client';
import { BulkCsvUpload } from './components/BulkCsvUpload';
import { LeadsTable } from './components/LeadsTable';
import { SingleLeadForm } from './components/SingleLeadForm';
import { TraceDrawer } from './components/TraceDrawer';
import { WebhookSettings } from './components/WebhookSettings';

function hasBatchHash(): boolean {
  return /^#batch=[A-Za-z0-9-]+$/.test(window.location.hash);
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
  const [items, setItems] = useState<LeadItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [searchQuery, setSearchQuery] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [loading, setLoading] = useState(true);
  const [selectedLeadId, setSelectedLeadId] = useState<string | null>(null);
  const [intakeTab, setIntakeTab] = useState<'single' | 'csv'>(() =>
    hasBatchHash() ? 'csv' : 'single',
  );
  const pageSize = 20;

  useEffect(() => {
    const onHash = () => {
      if (hasBatchHash()) setIntakeTab('csv');
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedQuery(searchQuery), 250);
    return () => window.clearTimeout(t);
  }, [searchQuery]);

  const refreshAll = useCallback(async (showWaking = false) => {
    const timer = showWaking ? window.setTimeout(() => setWaking(true), 3000) : null;
    try {
      const [st, list] = await Promise.all([
        fetchStats(),
        fetchLeads({ status: statusFilter, q: debouncedQuery, page, pageSize }),
      ]);
      setStats(st);
      setItems(list.items);
      setTotal(list.total);
    } catch {
      /* keep current view on transient errors */
    } finally {
      if (timer !== null) window.clearTimeout(timer);
      setWaking(false);
      setLoading(false);
    }
  }, [statusFilter, debouncedQuery, page]);

  useEffect(() => {
    refreshAll(true);
  }, [refreshAll]);

  // Auto-poll every 5 seconds while tab is visible; refresh immediately on tab return
  useEffect(() => {
    const tick = () => {
      if (!document.hidden) refreshAll(false);
    };
    const onVisibility = () => {
      if (!document.hidden) refreshAll(false);
    };
    const id = window.setInterval(tick, 5000);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      window.clearInterval(id);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [refreshAll]);

  return (
    <div className="max-w-6xl mx-auto p-6 space-y-5">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 pb-4">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">Lead Intake &amp; Triage Pipeline</h1>
          <p className="text-sm text-slate-600">Open-access B2B intake, live verification &amp; deterministic triage</p>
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

      <WebhookSettings />

      <section className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="flex border-b border-slate-200 bg-slate-50 px-4 pt-3 gap-2">
          <button
            type="button"
            onClick={() => setIntakeTab('single')}
            className={`px-4 py-2 text-sm font-semibold rounded-t-lg border-b-2 transition ${
              intakeTab === 'single'
                ? 'border-indigo-600 text-indigo-700 bg-white'
                : 'border-transparent text-slate-600 hover:text-slate-900'
            }`}
          >
            Single Lead
          </button>
          <button
            type="button"
            onClick={() => setIntakeTab('csv')}
            className={`px-4 py-2 text-sm font-semibold rounded-t-lg border-b-2 transition ${
              intakeTab === 'csv'
                ? 'border-indigo-600 text-indigo-700 bg-white'
                : 'border-transparent text-slate-600 hover:text-slate-900'
            }`}
          >
            Bulk CSV Upload
          </button>
        </div>
        <div className="p-4">
          {intakeTab === 'single' ? (
            <SingleLeadForm onCreated={() => refreshAll(false)} />
          ) : (
            <BulkCsvUpload
              onBatchUpdated={() => refreshAll(false)}
              onSelectLead={setSelectedLeadId}
            />
          )}
        </div>
      </section>

      <LeadsTable
        items={items}
        total={total}
        page={page}
        pageSize={pageSize}
        statusFilter={statusFilter}
        searchQuery={searchQuery}
        loading={loading}
        onStatusChange={(s) => {
          setStatusFilter(s);
          setPage(1);
        }}
        onSearchChange={(q) => {
          setSearchQuery(q);
          setPage(1);
        }}
        onPageChange={setPage}
        onSelectLead={setSelectedLeadId}
      />

      <TraceDrawer
        leadId={selectedLeadId}
        onClose={() => setSelectedLeadId(null)}
        onUpdated={() => refreshAll(false)}
      />
    </div>
  );
}
