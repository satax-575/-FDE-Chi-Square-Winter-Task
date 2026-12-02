import { useEffect, useState } from 'react';
import { fetchWebhookSetting, saveWebhookSetting } from '../api/client';

export function WebhookSettings() {
  const [url, setUrl] = useState('');
  const [savedUrl, setSavedUrl] = useState('');
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  useEffect(() => {
    fetchWebhookSetting()
      .then((res) => {
        setUrl(res.outbound_webhook_url);
        setSavedUrl(res.outbound_webhook_url);
      })
      .catch(() => {});
  }, []);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setMessage(null);
    try {
      const res = await saveWebhookSetting(url);
      setUrl(res.outbound_webhook_url);
      setSavedUrl(res.outbound_webhook_url);
      setMessage({
        type: 'ok',
        text: res.outbound_webhook_url ? 'Outbound webhook URL saved.' : 'Outbound webhook cleared.',
      });
    } catch (err) {
      setMessage({ type: 'err', text: err instanceof Error ? err.message : 'Save failed' });
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
      <form onSubmit={handleSave} className="flex flex-wrap items-center gap-3">
        <div className="min-w-[200px]">
          <div className="text-sm font-semibold text-slate-800">Outbound Webhook Destination</div>
          <div className="text-xs text-slate-500">
            Active: {savedUrl ? savedUrl : 'None configured (auto-deliveries skipped)'}
          </div>
        </div>
        <input
          type="url"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          placeholder="https://webhook.site/... or Slack / Discord webhook URL"
          className="flex-1 min-w-[260px] border border-slate-300 rounded-md px-3 py-1.5 text-sm"
        />
        <button
          type="submit"
          disabled={saving}
          className="px-3.5 py-1.5 rounded-md bg-slate-800 text-white text-sm font-medium hover:bg-slate-900 disabled:opacity-50"
        >
          {saving ? 'Saving...' : 'Save URL'}
        </button>
        {savedUrl && (
          <button
            type="button"
            disabled={saving}
            onClick={async () => {
              setSaving(true);
              setMessage(null);
              try {
                await saveWebhookSetting('');
                setUrl('');
                setSavedUrl('');
                setMessage({ type: 'ok', text: 'Outbound webhook cleared.' });
              } finally {
                setSaving(false);
              }
            }}
            className="px-3 py-1.5 rounded-md border border-slate-300 text-slate-700 text-sm hover:bg-slate-50"
          >
            Clear
          </button>
        )}
      </form>
      {message && (
        <p className={`mt-2 text-xs font-medium ${message.type === 'ok' ? 'text-emerald-700' : 'text-rose-700'}`}>
          {message.text}
        </p>
      )}
    </section>
  );
}
