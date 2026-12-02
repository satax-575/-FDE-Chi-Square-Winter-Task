import { LeadItem } from '../api/client';
import { StatusBadge } from './StatusBadge';

const TABS = ['ALL', 'AUTO_QUALIFIED', 'NEEDS_REVIEW', 'APPROVED', 'REJECTED'];

interface Props {
  items: LeadItem[];
  total: number;
  page: number;
  pageSize: number;
  statusFilter: string;
  searchQuery: string;
  loading: boolean;
  onStatusChange: (s: string) => void;
  onSearchChange: (q: string) => void;
  onPageChange: (p: number) => void;
  onSelectLead: (leadId: string) => void;
}

export function LeadsTable({
  items,
  total,
  page,
  pageSize,
  statusFilter,
  searchQuery,
  loading,
  onStatusChange,
  onSearchChange,
  onPageChange,
  onSelectLead,
}: Props) {
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const exportParams = new URLSearchParams();
  if (statusFilter && statusFilter !== 'ALL') exportParams.set('status', statusFilter);
  if (searchQuery.trim()) exportParams.set('q', searchQuery.trim());
  const exportQs = exportParams.toString();
  const exportUrl = exportQs ? `/api/leads/export?${exportQs}` : '/api/leads/export';

  return (
    <section className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
      <div className="p-4 border-b border-slate-200 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap gap-1.5">
          {TABS.map((tab) => (
            <button
              key={tab}
              type="button"
              onClick={() => onStatusChange(tab)}
              className={`px-3 py-1.5 rounded-md text-xs font-semibold transition ${
                statusFilter === tab
                  ? 'bg-teal-700 text-white'
                  : 'bg-slate-100 text-slate-700 hover:bg-slate-200'
              }`}
            >
              {tab}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            type="search"
            value={searchQuery}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="Search raw text or reason..."
            className="border border-slate-300 rounded-md px-3 py-1.5 text-sm w-56"
          />
          <a
            href={exportUrl}
            className="px-3 py-1.5 rounded-md border border-slate-300 text-slate-700 text-sm font-medium hover:bg-slate-50"
          >
            Export CSV
          </a>
        </div>
      </div>

      {items.length === 0 ? (
        <div className="p-10 text-center text-sm text-slate-500">
          {loading ? 'Loading leads...' : 'No leads match the current filter.'}
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="bg-slate-50 text-xs uppercase text-slate-600 border-b border-slate-200">
              <tr>
                <th className="px-4 py-3">Company / Contact</th>
                <th className="px-4 py-3">Email</th>
                <th className="px-4 py-3">Intent</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Webhook</th>
                <th className="px-4 py-3">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {items.map((lead) => (
                <tr
                  key={lead.lead_id}
                  onClick={() => onSelectLead(lead.lead_id)}
                  className="hover:bg-slate-50 cursor-pointer transition"
                >
                  <td className="px-4 py-3">
                    <div className="font-medium text-slate-900">
                      {lead.extracted.company_name || lead.extracted.contact_name || 'Unknown'}
                    </div>
                    <div className="text-xs text-slate-500 truncate max-w-xs">
                      {lead.extracted.summary}
                    </div>
                  </td>
                  <td className="px-4 py-3 text-slate-700">{lead.extracted.email || '—'}</td>
                  <td className="px-4 py-3 text-xs font-medium text-slate-700">
                    {lead.extracted.intent} ({lead.extracted.urgency})
                  </td>
                  <td className="px-4 py-3"><StatusBadge value={lead.status} /></td>
                  <td className="px-4 py-3"><StatusBadge value={lead.webhook_state} /></td>
                  <td className="px-4 py-3 text-xs text-slate-500 whitespace-nowrap">
                    {new Date(lead.created_at).toLocaleString()}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="p-3 border-t border-slate-200 flex items-center justify-between text-xs text-slate-600">
        <span>Showing {items.length} of {total} leads</span>
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={page <= 1}
            onClick={() => onPageChange(page - 1)}
            className="px-2.5 py-1 rounded border border-slate-300 disabled:opacity-40"
          >
            Prev
          </button>
          <span>Page {page} of {totalPages}</span>
          <button
            type="button"
            disabled={page >= totalPages}
            onClick={() => onPageChange(page + 1)}
            className="px-2.5 py-1 rounded border border-slate-300 disabled:opacity-40"
          >
            Next
          </button>
        </div>
      </div>
    </section>
  );
}
