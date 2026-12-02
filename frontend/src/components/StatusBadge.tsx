const STATUS_STYLES: Record<string, string> = {
  AUTO_QUALIFIED: 'bg-emerald-100 text-emerald-800 border-emerald-200',
  APPROVED: 'bg-blue-100 text-blue-800 border-blue-200',
  NEEDS_REVIEW: 'bg-amber-100 text-amber-800 border-amber-200',
  REJECTED: 'bg-rose-100 text-rose-800 border-rose-200',
  SENT: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  PENDING: 'bg-amber-50 text-amber-700 border-amber-200',
  FAILED: 'bg-rose-50 text-rose-700 border-rose-200',
  NONE: 'bg-slate-100 text-slate-600 border-slate-200',
};

export function StatusBadge({ value }: { value: string }) {
  const cls = STATUS_STYLES[value] || 'bg-slate-100 text-slate-700 border-slate-200';
  return (
    <span className={`inline-block px-2 py-0.5 text-xs font-semibold rounded border ${cls}`}>
      {value}
    </span>
  );
}
