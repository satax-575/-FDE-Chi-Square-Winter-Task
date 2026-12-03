import { DragEvent, useCallback, useEffect, useRef, useState } from 'react';
import {
  BatchDetail,
  BatchSummary,
  fetchBatchDetail,
  fetchBatches,
  uploadBatchCsv,
} from '../api/client';
import { StatusBadge } from './StatusBadge';

const SAMPLE_CSV = [
  'source,raw_text',
  'email,"Hi, I\'m Aarav from Northstar Robotics (northstar.ai). Need a custom workflow integration by next month, budget $12k. Reach me at aarav@northstar.ai"',
  'form,"BUY CHEAP FOLLOWERS NOW CLICK HERE!!!"',
  'dm,"looking for help with a billing bug on our account, no email attached"',
].join('\r\n');

function readBatchIdFromHash(): string | null {
  const match = window.location.hash.match(/^#batch=([A-Za-z0-9-]+)$/);
  return match ? match[1] : null;
}

function rowStatusClass(status: string): string {
  switch (status) {
    case 'DONE':
      return 'bg-emerald-100 text-emerald-800';
    case 'FAILED':
      return 'bg-rose-100 text-rose-800';
    case 'DUPLICATE':
      return 'bg-slate-200 text-slate-700';
    case 'PROCESSING':
      return 'bg-blue-100 text-blue-800';
    default:
      return 'bg-amber-100 text-amber-800';
  }
}

interface Props {
  onBatchUpdated: () => void;
  onSelectLead: (leadId: string) => void;
}

export function BulkCsvUpload({ onBatchUpdated, onSelectLead }: Props) {
  const [batchId, setBatchId] = useState<string | null>(() => readBatchIdFromHash());
  const [batch, setBatch] = useState<BatchDetail | null>(null);
  const [recent, setRecent] = useState<BatchSummary[]>([]);
  const [uploading, setUploading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const lastProcessedRef = useRef<number>(-1);
  const onBatchUpdatedRef = useRef(onBatchUpdated);
  useEffect(() => {
    onBatchUpdatedRef.current = onBatchUpdated;
  });

  const loadRecent = useCallback(async () => {
    try {
      const res = await fetchBatches();
      setRecent(res.items);
    } catch {
      /* ignore transient fetch error */
    }
  }, []);

  useEffect(() => {
    loadRecent();
  }, [loadRecent]);

  useEffect(() => {
    const onHashChange = () => {
      const id = readBatchIdFromHash();
      setBatchId(id);
    };
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  const loadBatch = useCallback(
    async (id: string) => {
      try {
        const detail = await fetchBatchDetail(id);
        setBatch(detail);
        setError(null);
        if (detail.processed_rows !== lastProcessedRef.current) {
          lastProcessedRef.current = detail.processed_rows;
          onBatchUpdatedRef.current();
        }
        if (
          detail.status === 'COMPLETED' ||
          detail.status === 'COMPLETED_WITH_ERRORS' ||
          detail.status === 'FAILED'
        ) {
          loadRecent();
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Failed to load batch');
      }
    },
    [loadRecent],
  );

  useEffect(() => {
    if (!batchId) {
      setBatch(null);
      return;
    }
    lastProcessedRef.current = -1;
    loadBatch(batchId);
  }, [batchId, loadBatch]);

  const isRunning = batch?.status === 'PENDING' || batch?.status === 'PROCESSING';

  useEffect(() => {
    if (!batchId || !isRunning) return;
    const poll = () => {
      if (!document.hidden) loadBatch(batchId);
    };
    const onVis = () => {
      if (!document.hidden) loadBatch(batchId);
    };
    const id = window.setInterval(poll, 1500);
    document.addEventListener('visibilitychange', onVis);
    return () => {
      window.clearInterval(id);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [batchId, isRunning, loadBatch]);

  async function handleFile(file: File | null | undefined) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.csv')) {
      setError('Please select a .csv file.');
      return;
    }
    setUploading(true);
    setError(null);
    try {
      const created = await uploadBatchCsv(file);
      window.location.hash = `batch=${created.batch_id}`;
      setBatchId(created.batch_id);
      await loadRecent();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'CSV upload failed');
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  }

  function handleDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragging(false);
    handleFile(e.dataTransfer.files?.[0]);
  }

  function downloadSampleCsv() {
    const blob = new Blob([SAMPLE_CSV], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'sample_leads.csv';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  const pct =
    batch && batch.total_rows > 0
      ? Math.min(100, Math.round((batch.processed_rows / batch.total_rows) * 100))
      : 0;

  const isInterrupted = Boolean(
    batch?.rows.some((r) => r.error?.toLowerCase().includes('interrupted by server restart')),
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-slate-600">
          Required columns: <code className="bg-slate-100 px-1 rounded">source</code>,{' '}
          <code className="bg-slate-100 px-1 rounded">raw_text</code> (optional:{' '}
          <code className="bg-slate-100 px-1 rounded">external_id</code>). Max 100 rows, 1 MB.
        </p>
        <button
          type="button"
          onClick={downloadSampleCsv}
          className="text-xs font-medium text-indigo-700 hover:text-indigo-900 underline"
        >
          Download sample CSV
        </button>
      </div>

      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={handleDrop}
        className={`border-2 border-dashed rounded-lg p-6 text-center transition ${
          dragging ? 'border-indigo-500 bg-indigo-50' : 'border-slate-300 bg-slate-50'
        }`}
      >
        <input
          ref={fileInputRef}
          type="file"
          accept=".csv,text/csv"
          disabled={uploading}
          onChange={(e) => handleFile(e.target.files?.[0])}
          className="hidden"
          id="bulk-csv-input"
        />
        <label
          htmlFor="bulk-csv-input"
          className="inline-block px-4 py-2 rounded-lg bg-indigo-600 text-white text-sm font-medium hover:bg-indigo-700 cursor-pointer"
        >
          {uploading ? 'Uploading...' : 'Choose .csv File'}
        </label>
        <p className="text-xs text-slate-500 mt-2">or drag and drop a .csv file here</p>
      </div>

      <p className="text-xs text-slate-500">
        Note: Large CSV files (up to 100 rows) take a few minutes to finish because of the LLM rate
        limit (batch traffic is capped at 70% of RPM so live single-lead submissions stay responsive).
      </p>

      {error && (
        <div className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-rose-800 text-sm">
          {error}
        </div>
      )}

      {recent.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="text-slate-600 font-medium">Recent batches:</span>
          <select
            value={batchId || ''}
            onChange={(e) => {
              const id = e.target.value || null;
              if (id) {
                window.location.hash = `batch=${id}`;
                setBatchId(id);
              }
            }}
            className="border border-slate-300 rounded px-2 py-1 text-xs bg-white"
          >
            <option value="">Select a recent batch...</option>
            {recent.map((b) => (
              <option key={b.batch_id} value={b.batch_id}>
                {b.filename} — {b.status} ({b.processed_rows}/{b.total_rows})
              </option>
            ))}
          </select>
        </div>
      )}

      {batch && (
        <div className="border border-slate-200 rounded-lg p-4 space-y-3 bg-slate-50/60">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <span className="font-semibold text-sm text-slate-900">{batch.filename}</span>
              <span className="ml-2 text-xs text-slate-500">
                ({batch.processed_rows}/{batch.total_rows} processed)
              </span>
            </div>
            <span className={`px-2.5 py-0.5 rounded-full text-xs font-semibold ${rowStatusClass(batch.status === 'COMPLETED' ? 'DONE' : batch.status)}`}>
              {batch.status}
            </span>
          </div>

          <div className="w-full bg-slate-200 rounded-full h-2 overflow-hidden">
            <div
              className="bg-indigo-600 h-2 transition-all duration-300"
              style={{ width: `${pct}%` }}
            />
          </div>

          <div className="flex flex-wrap gap-2 text-xs font-medium">
            <span className="px-2 py-0.5 rounded bg-slate-200 text-slate-800">
              Total: {batch.total_rows}
            </span>
            <span className="px-2 py-0.5 rounded bg-emerald-100 text-emerald-800">
              Succeeded: {batch.succeeded_rows}
            </span>
            <span className="px-2 py-0.5 rounded bg-slate-200 text-slate-700">
              Duplicates: {batch.duplicate_rows}
            </span>
            <span className="px-2 py-0.5 rounded bg-rose-100 text-rose-800">
              Failed: {batch.failed_rows}
            </span>
          </div>

          {isInterrupted && (
            <div className="p-3 rounded-lg bg-amber-50 border border-amber-300 text-amber-900 text-xs">
              Interrupted by server restart — please re-upload the CSV. Rows that already finished
              kept their saved leads, and deduplication will skip them automatically.
            </div>
          )}

          <div className="overflow-x-auto bg-white border border-slate-200 rounded-lg">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-100 text-slate-700 border-b border-slate-200">
                <tr>
                  <th className="py-2 px-3">Row</th>
                  <th className="py-2 px-3">External ID</th>
                  <th className="py-2 px-3">Row Status</th>
                  <th className="py-2 px-3">Lead Status</th>
                  <th className="py-2 px-3">Error</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {batch.rows.map((r) => (
                  <tr key={r.row_index} className="hover:bg-slate-50">
                    <td className="py-2 px-3 font-mono text-slate-600">{r.row_index}</td>
                    <td className="py-2 px-3 text-slate-700">{r.external_id || '—'}</td>
                    <td className="py-2 px-3">
                      <span className={`px-2 py-0.5 rounded-full font-semibold ${rowStatusClass(r.status)}`}>
                        {r.status}
                      </span>
                    </td>
                    <td className="py-2 px-3">
                      {r.lead_id && r.lead_status ? (
                        <button
                          type="button"
                          onClick={() => onSelectLead(r.lead_id!)}
                          className="hover:underline"
                        >
                          <StatusBadge value={r.lead_status} />
                        </button>
                      ) : (
                        <span className="text-slate-400">—</span>
                      )}
                    </td>
                    <td className={`py-2 px-3 ${r.error ? 'text-rose-700' : 'text-slate-500'}`}>
                   {r.error || (r.status === 'DUPLICATE' ? 'Already ingested (duplicate of an existing lead)' : '—')}
                  </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
