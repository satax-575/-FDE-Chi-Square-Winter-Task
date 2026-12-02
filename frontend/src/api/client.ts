export interface ExtractedLead {
  contact_name: string | null;
  email: string | null;
  company_name: string | null;
  company_domain: string | null;
  intent: 'SALES' | 'PARTNERSHIP' | 'SUPPORT' | 'SPAM' | 'UNKNOWN';
  urgency: 'HIGH' | 'MEDIUM' | 'LOW';
  budget: string | null;
  summary: string;
  confidence_score: number;
  missing_fields: string[];
  phone: string | null;
  job_title: string | null;
}

export interface EnrichmentResult {
  domain_valid: boolean;
  is_free_email: boolean;
  website_live: boolean;
  website_status_code: number | null;
  website_title: string | null;
  enrichment_errors: string[];
  mx_records_found: boolean;
}

export interface LeadItem {
  lead_id: string;
  source: string;
  status: 'AUTO_QUALIFIED' | 'NEEDS_REVIEW' | 'APPROVED' | 'REJECTED';
  webhook_state: 'NONE' | 'PENDING' | 'SENT' | 'FAILED';
  extracted: ExtractedLead;
  enrichment: EnrichmentResult;
  routing_reason: string;
  extraction_failed?: boolean;
  injection_flagged?: boolean;
  created_at: string;
  is_duplicate?: boolean;
}

export interface LeadTraceItem {
  id: string;
  stage: string;
  status: string;
  payload: Record<string, unknown>;
  duration_ms: number;
  created_at: string;
}

export interface WebhookDeliveryItem {
  id: string;
  trigger: string;
  target_url: string;
  http_status: number | null;
  response_body: string | null;
  error_message: string | null;
  succeeded: boolean;
  attempt_number: number;
  created_at: string;
}

export interface LeadDetail extends LeadItem {
  external_id: string | null;
  raw_text: string;
  updated_at: string;
  traces: LeadTraceItem[];
  webhook_deliveries: WebhookDeliveryItem[];
}

export interface Stats {
  total: number;
  auto_qualified: number;
  needs_review: number;
  approved: number;
  rejected: number;
}

async function parseJsonSafe(res: Response) {
  const text = await res.text();
  try {
    return JSON.parse(text);
  } catch {
    throw new Error(`HTTP ${res.status}: ${text.slice(0, 300)}`);
  }
}

export async function fetchStats(): Promise<Stats> {
  const res = await fetch('/api/stats');
  const data = await parseJsonSafe(res);
  if (!res.ok) throw new Error(data?.error?.message || 'Failed to load stats');
  return data;
}

export async function fetchLeads(params: {
  status: string;
  q: string;
  page: number;
  pageSize: number;
}): Promise<{ total: number; page: number; page_size: number; items: LeadItem[] }> {
  const sp = new URLSearchParams();
  if (params.status && params.status !== 'ALL') sp.set('status', params.status);
  if (params.q.trim()) sp.set('q', params.q.trim());
  sp.set('page', String(params.page));
  sp.set('page_size', String(params.pageSize));
  const res = await fetch(`/api/leads?${sp.toString()}`);
  const data = await parseJsonSafe(res);
  if (!res.ok) throw new Error(data?.error?.message || 'Failed to load leads');
  return data;
}

export async function fetchLeadDetail(leadId: string): Promise<LeadDetail> {
  const res = await fetch(`/api/leads/${leadId}`);
  const data = await parseJsonSafe(res);
  if (!res.ok) throw new Error(data?.error?.message || 'Failed to load lead detail');
  return data;
}

export async function ingestLead(source: string, rawText: string): Promise<LeadItem> {
  const res = await fetch('/api/ingest', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source, raw_text: rawText }),
  });
  const data = await parseJsonSafe(res);
  if (!res.ok) throw new Error(data?.error?.message || 'Submission failed');
  return data;
}

export async function reviewLead(
  leadId: string,
  payload: Record<string, unknown>,
): Promise<LeadItem> {
  const res = await fetch(`/api/leads/${leadId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const data = await parseJsonSafe(res);
  if (!res.ok) throw new Error(data?.error?.message || 'Review update failed');
  return data;
}

export async function retryWebhook(leadId: string): Promise<{ succeeded: boolean; error?: string }> {
  const res = await fetch(`/api/leads/${leadId}/retry-webhook`, { method: 'POST' });
  const data = await parseJsonSafe(res);
  if (!res.ok) throw new Error(data?.error?.message || 'Retry failed');
  return data;
}

export async function fetchWebhookSetting(): Promise<{ outbound_webhook_url: string; updated_at: string | null }> {
  const res = await fetch('/api/settings/webhook');
  const data = await parseJsonSafe(res);
  if (!res.ok) throw new Error(data?.error?.message || 'Failed to load webhook setting');
  return data;
}

export async function saveWebhookSetting(url: string): Promise<{ outbound_webhook_url: string; updated_at: string | null }> {
  const res = await fetch('/api/settings/webhook', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ outbound_webhook_url: url }),
  });
  const data = await parseJsonSafe(res);
  if (!res.ok) throw new Error(data?.error?.message || 'Failed to save webhook URL');
  return data;
}

export interface BatchSummary {
  batch_id: string;
  filename: string;
  total_rows: number;
  processed_rows: number;
  succeeded_rows: number;
  failed_rows: number;
  duplicate_rows: number;
  status: 'PENDING' | 'PROCESSING' | 'COMPLETED' | 'COMPLETED_WITH_ERRORS' | 'FAILED';
  created_at: string;
  completed_at: string | null;
}

export interface BatchRowItem {
  row_index: number;
  external_id: string | null;
  status: 'PENDING' | 'PROCESSING' | 'DONE' | 'FAILED' | 'DUPLICATE';
  lead_id: string | null;
  lead_status: 'AUTO_QUALIFIED' | 'NEEDS_REVIEW' | 'APPROVED' | 'REJECTED' | null;
  error: string | null;
}

export interface BatchDetail extends BatchSummary {
  rows: BatchRowItem[];
}

export interface BatchCreateResponse {
  batch_id: string;
  total_rows: number;
  status: string;
}

export async function uploadBatchCsv(file: File): Promise<BatchCreateResponse> {
  const form = new FormData();
  form.append('file', file);
  const res = await fetch('/api/batches', {
    method: 'POST',
    body: form,
  });
  const data = await parseJsonSafe(res);
  if (!res.ok) throw new Error(data?.error?.message || 'CSV upload failed');
  return data;
}

export async function fetchBatches(): Promise<{ items: BatchSummary[] }> {
  const res = await fetch('/api/batches');
  const data = await parseJsonSafe(res);
  if (!res.ok) throw new Error(data?.error?.message || 'Failed to load batches');
  return data;
}

export async function fetchBatchDetail(batchId: string): Promise<BatchDetail> {
  const res = await fetch(`/api/batches/${encodeURIComponent(batchId)}`);
  const data = await parseJsonSafe(res);
  if (!res.ok) throw new Error(data?.error?.message || 'Failed to load batch status');
  return data;
}
