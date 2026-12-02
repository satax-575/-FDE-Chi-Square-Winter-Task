import csv
from dataclasses import dataclass
import io
from typing import Any

from app.pipeline.dedupe import compute_dedupe_hash, sanitize_text
from app.schemas.lead import VALID_SOURCES

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
MAX_CSV_BYTES = 1024 * 1024  # 1 MB
MAX_CSV_ROWS = 100
MAX_RAW_TEXT_BYTES = 20 * 1024
MAX_EXTERNAL_ID_CHARS = 255


class CsvParseError(Exception):
    def __init__(self, code: str, message: str, field: str | None = "file") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field


@dataclass
class ParsedCsvRow:
    row_index: int
    source: str
    raw_text: str
    external_id: str | None
    pre_error: str | None = None
    is_file_duplicate: bool = False


def parse_batch_csv(raw_bytes: bytes) -> list[ParsedCsvRow]:
    if not raw_bytes:
        raise CsvParseError("EMPTY_CSV", "Uploaded CSV file is empty.")
    if len(raw_bytes) > MAX_CSV_BYTES:
        raise CsvParseError("CSV_TOO_LARGE", "CSV file exceeds the 1 MB maximum size.")

    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CsvParseError("INVALID_UTF8", "CSV file must be valid UTF-8 text.")

    if not text.strip():
        raise CsvParseError("EMPTY_CSV", "Uploaded CSV file is empty.")

    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames:
        raise CsvParseError("MISSING_HEADERS", "CSV file has no header row.")

    normalized_headers = [(h or "").strip().lower() for h in reader.fieldnames]
    reader.fieldnames = normalized_headers

    if "source" not in normalized_headers or "raw_text" not in normalized_headers:
        raise CsvParseError(
            "MISSING_HEADERS",
            "CSV must include 'source' and 'raw_text' header columns.",
        )

    rows: list[ParsedCsvRow] = []
    seen_hashes: set[str] = set()
    data_row_index = 0

    for raw_row in reader:
        # Ignore extra columns stored under None key
        values = [v for k, v in raw_row.items() if k is not None]
        if all(v is None or not str(v).strip() for v in values):
            continue

        data_row_index += 1
        if data_row_index > MAX_CSV_ROWS:
            raise CsvParseError("TOO_MANY_ROWS", f"CSV exceeds the maximum of {MAX_CSV_ROWS} data rows.")

        raw_source = (raw_row.get("source") or "").strip().lower()
        raw_text_val = raw_row.get("raw_text") or ""
        ext_id_val = (raw_row.get("external_id") or "").strip() or None

        cleaned_text = sanitize_text(raw_text_val)
        pre_error: str | None = None
        if not raw_source:
            raw_source = "form"
        if raw_source not in VALID_SOURCES:
            pre_error = f"Invalid source '{raw_source}'"
        elif not cleaned_text.strip():
            pre_error = "raw_text is empty"
        elif len(cleaned_text.encode("utf-8")) > MAX_RAW_TEXT_BYTES:
            pre_error = "raw_text exceeds 20 KB"
        elif ext_id_val and len(ext_id_val) > MAX_EXTERNAL_ID_CHARS:
            pre_error = f"external_id exceeds {MAX_EXTERNAL_ID_CHARS} characters"

        is_file_dup = False
        if pre_error is None:
            h = compute_dedupe_hash(raw_source, cleaned_text)
            if h in seen_hashes:
                is_file_dup = True
            else:
                seen_hashes.add(h)

        rows.append(
            ParsedCsvRow(
                row_index=data_row_index,
                source=raw_source,
                raw_text=cleaned_text,
                external_id=ext_id_val,
                pre_error=pre_error,
                is_file_duplicate=is_file_dup,
            )
        )

    if not rows:
        raise CsvParseError("HEADER_ONLY_CSV", "CSV contains headers but no data rows.")

    return rows


def sanitize_csv_cell(value: Any) -> str:
    if value is None:
        return ""
    s = str(value)
    if s.startswith(_FORMULA_PREFIXES):
        return "'" + s
    return s


def export_leads_to_csv(leads: list[Any]) -> str:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    headers = [
        "lead_id",
        "created_at",
        "source",
        "status",
        "webhook_state",
        "contact_name",
        "email",
        "phone",
        "company_name",
        "company_domain",
        "intent",
        "urgency",
        "budget",
        "confidence_score",
        "domain_valid",
        "is_free_email",
        "website_live",
        "website_status_code",
        "routing_reason",
        "summary",
    ]
    writer.writerow(headers)
    for lead in leads:
        ext = lead.extracted_json or {}
        enr = lead.enrichment_json or {}
        row = [
            lead.id,
            lead.created_at.isoformat() if lead.created_at else "",
            lead.source,
            lead.status,
            lead.webhook_state,
            ext.get("contact_name"),
            ext.get("email"),
            ext.get("phone"),
            ext.get("company_name"),
            ext.get("company_domain"),
            ext.get("intent"),
            ext.get("urgency"),
            ext.get("budget"),
            ext.get("confidence_score"),
            enr.get("domain_valid"),
            enr.get("is_free_email"),
            enr.get("website_live"),
            enr.get("website_status_code"),
            lead.routing_reason,
            ext.get("summary"),
        ]
        writer.writerow([sanitize_csv_cell(cell) for cell in row])
    return buf.getvalue()
