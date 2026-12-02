import pytest
from app.utils.csv_utils import CsvParseError, parse_batch_csv, sanitize_csv_cell


def test_formula_injection_sanitizer_prefixes_all_triggers():
    assert sanitize_csv_cell("=CMD()") == "'=CMD()"
    assert sanitize_csv_cell("+919876543210") == "'+919876543210"
    assert sanitize_csv_cell("-1+1") == "'-1+1"
    assert sanitize_csv_cell("@SUM(A1:A2)") == "'@SUM(A1:A2)"
    assert sanitize_csv_cell("\t=1+1") == "'\t=1+1"
    assert sanitize_csv_cell("\r=1+1") == "'\r=1+1"
    assert sanitize_csv_cell("Acme Logistics") == "Acme Logistics"


async def test_export_honors_status_and_search_q(client):
    r1 = await client.post("/api/ingest", json={"source": "email", "raw_text": "Alpha logistics inquiry"})
    r2 = await client.post("/api/ingest", json={"source": "form", "raw_text": "Beta clinic inquiry"})
    id_alpha = r1.json()["lead_id"]
    id_beta = r2.json()["lead_id"]

    r_exp = await client.get("/api/leads/export?status=NEEDS_REVIEW&q=Alpha")
    assert r_exp.status_code == 200
    assert "text/csv" in r_exp.headers["content-type"]
    body = r_exp.text
    assert id_alpha in body
    assert id_beta not in body


def test_csv_parse_bom_mixed_case_multiline_blank_short_long_and_dupes():
    csv_text = (
        "\ufeff  Source , RAW_TEXT , External_Id \r\n"
        'email,"Line 1\nLine 2 about Acme",EXT-1,extra_col_ignored\r\n'
        "\r\n"
        'email,"Line 1\nLine 2 about Acme",EXT-2\r\n'
        "dm,Short row without external id\r\n"
    ).encode("utf-8")
    rows = parse_batch_csv(csv_text)
    assert len(rows) == 3
    assert rows[0].source == "email" and "Line 2" in rows[0].raw_text and rows[0].is_file_duplicate is False
    assert rows[1].is_file_duplicate is True
    assert rows[2].source == "dm" and rows[2].external_id is None


@pytest.mark.parametrize(
    "raw_bytes,expected_code",
    [
        (b"", "EMPTY_CSV"),
        (b"source,raw_text\n", "HEADER_ONLY_CSV"),
        (b"foo,bar\n1,2\n", "MISSING_HEADERS"),
        (b"\xff\xfe\x00\x00", "INVALID_UTF8"),
        (("source,raw_text\n" + "".join(f"email,lead {i}\n" for i in range(101))).encode(), "TOO_MANY_ROWS"),
        (b"source,raw_text\n" + (b"a" * (1024 * 1024 + 10)), "CSV_TOO_LARGE"),
    ],
    ids=["empty", "header_only", "missing_headers", "invalid_utf8", "too_many_rows", "too_large"],
)
def test_csv_parse_error_cases(raw_bytes, expected_code):
    with pytest.raises(CsvParseError) as exc:
        parse_batch_csv(raw_bytes)
    assert exc.value.code == expected_code
