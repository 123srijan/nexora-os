"""NEXORA OS v6.4 Document & Bulk Import Center Engine.

Supports:
- Searchable PDFs (pypdf)
- Scanned PDFs & JPG/PNG images (Tesseract OCR via pytesseract + pdftoppm/Pillow, graceful fallback)
- CSV, Excel (.xlsx via openpyxl), and pasted text
- Targets: customers, leads, invoices, finance_records
- Strict magic-byte signature validation, size/row limits, malware scanning,
  and pre-save duplicate detection. Saves NOTHING until explicit user confirmation.
"""
from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from storage import MalwareScannerHook

MAX_IMPORT_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_IMPORT_ROWS = 500

ALLOWED_IMPORT_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".csv", ".xlsx", ".txt"}
VALID_TARGETS = {"customers", "leads", "invoices", "finance_records"}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?:\+?\d[\d\-\s]{7,15}\d)")
AMOUNT_RE = re.compile(r"(?:₹|INR|Rs\.?|USD|\$)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)")
DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4})\b")

_SCANNER = MalwareScannerHook()


def normalize_email(val: str | None) -> str:
    return (val or "").strip().lower()


def validate_import_file(filename: str, data: bytes) -> tuple[bool, str, str]:
    """Validate extension, magic-byte file signature, size, and malware signature."""
    if not filename or "." not in filename:
        return False, "File must include a valid extension (.pdf, .jpg, .png, .csv, .xlsx, .txt).", ""
    ext = "." + filename.rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_IMPORT_EXTENSIONS:
        return False, f"File type '{ext}' is not supported for import. Allowed: {', '.join(sorted(ALLOWED_IMPORT_EXTENSIONS))}", ""
    if not data:
        return False, "Uploaded file is empty.", ""
    if len(data) > MAX_IMPORT_BYTES:
        return False, f"File exceeds the {MAX_IMPORT_BYTES // (1024 * 1024)} MB import limit.", ""

    # Magic-byte signature checks
    if ext == ".pdf" and not data.startswith(b"%PDF-"):
        return False, "Invalid PDF file signature.", ""
    if ext == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False, "Invalid PNG image signature.", ""
    if ext in (".jpg", ".jpeg") and not data.startswith(b"\xff\xd8\xff"):
        return False, "Invalid JPEG image signature.", ""
    if ext == ".xlsx" and not data.startswith(b"PK\x03\x04"):
        return False, "Invalid Excel (.xlsx) file signature.", ""
    if ext in (".csv", ".txt"):
        if b"\x00" in data[:4096]:
            return False, "Binary content detected in text/CSV file.", ""

    ok, msg = _SCANNER.scan_bytes(data, filename)
    if not ok:
        return False, msg, ""
    return True, "ok", ext


def _ocr_image_bytes(img_bytes: bytes) -> tuple[str, bool]:
    try:
        from PIL import Image
        import pytesseract
        if not shutil.which("tesseract"):
            return "", False
        im = Image.open(io.BytesIO(img_bytes))
        text = pytesseract.image_to_string(im) or ""
        return text.strip(), True
    except Exception:
        return "", False


def _extract_pdf_pages(data: bytes) -> list[tuple[str, str, str]]:
    """Returns list of (source_ref, text, extraction_method) per page."""
    pages_out: list[tuple[str, str, str]] = []
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        for idx, page in enumerate(reader.pages[:30], start=1):
            txt = (page.extract_text() or "").strip()
            if txt:
                pages_out.append((f"Page {idx}", txt, "pdf_text"))
            else:
                # Scanned page fallback via pdftoppm + tesseract OCR
                ocr_text = _ocr_pdf_page(data, idx)
                pages_out.append((f"Page {idx} (OCR)", ocr_text, "ocr" if ocr_text else "ocr_unavailable"))
    except Exception:
        pass
    return pages_out


def _ocr_pdf_page(pdf_bytes: bytes, page_num: int) -> str:
    if not shutil.which("pdftoppm") or not shutil.which("tesseract"):
        return ""
    try:
        with tempfile.TemporaryDirectory() as tmpd:
            pdf_path = Path(tmpd) / "in.pdf"
            pdf_path.write_bytes(pdf_bytes)
            out_prefix = str(Path(tmpd) / "page")
            subprocess.run(
                ["pdftoppm", "-png", "-f", str(page_num), "-l", str(page_num), str(pdf_path), out_prefix],
                check=False, capture_output=True, timeout=15,
            )
            pngs = sorted(Path(tmpd).glob("page*.png"))
            if not pngs:
                return ""
            txt, _ = _ocr_image_bytes(pngs[0].read_bytes())
            return txt
    except Exception:
        return ""


def _parse_amount(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    cleaned = re.sub(r"[₹$,\s]|INR|Rs\.?", "", s, flags=re.IGNORECASE)
    try:
        val = Decimal(cleaned)
        return val if val >= 0 else None
    except InvalidOperation:
        return None


def _normalize_tabular_row(raw_map: dict[str, Any], target_type: str, source_ref: str) -> dict[str, Any]:
    low = {str(k).strip().lower(): ("" if v is None else str(v).strip()) for k, v in raw_map.items() if k is not None}

    def pick(*keys: str) -> str:
        for k in keys:
            for rk, rv in low.items():
                if rk == k or k in rk:
                    if rv:
                        return rv
        return ""

    errors: list[str] = []
    confidence = "high"

    if target_type in ("customers", "leads"):
        name = pick("name", "full_name", "customer", "client", "lead", "contact")
        email = normalize_email(pick("email", "e-mail", "mail"))
        company = pick("company", "organisation", "organization", "business", "account")
        phone = pick("phone", "mobile", "tel", "contact_number")
        if not name:
            errors.append("Missing required name.")
            confidence = "low"
        if email and not EMAIL_RE.fullmatch(email):
            errors.append(f"Invalid email format: {email}")
            confidence = "low"
        fields: dict[str, Any] = {
            "name": name,
            "company": company,
            "email": email,
            "phone": phone,
        }
        if target_type == "customers":
            fields["category"] = pick("category", "segment", "type") or "SMB"
            fields["notes"] = pick("notes", "remarks", "comment")
        else:
            est = _parse_amount(pick("est_value", "value", "amount", "deal_value", "budget"))
            fields["est_value"] = float(est) if est is not None else 0.0
            fields["source"] = pick("source", "channel") or "Bulk Import"
            fields["status"] = (pick("status", "stage") or "NEW").upper()
            if fields["status"] not in ("NEW", "CONTACTED", "QUALIFIED", "PROPOSAL", "WON", "LOST"):
                fields["status"] = "NEW"
    elif target_type == "invoices":
        customer_name = pick("customer_name", "customer", "client", "name", "party")
        amt = _parse_amount(pick("amount", "total", "grand_total", "value"))
        tax = _parse_amount(pick("tax_amount", "tax", "gst")) or Decimal("0")
        due_date = pick("due_date", "due", "date")
        if not customer_name:
            errors.append("Missing customer name.")
            confidence = "low"
        if amt is None or amt <= 0:
            errors.append("Amount must be greater than 0.")
            confidence = "low"
        fields = {
            "customer_name": customer_name,
            "amount": float(amt) if amt is not None else 0.0,
            "tax_amount": float(tax),
            "due_date": due_date,
            "status": "PENDING",
        }
    else:  # finance_records
        rec_type = (pick("record_type", "type", "entry_type") or "INCOME").upper()
        if rec_type in ("REVENUE", "CREDIT", "SALE", "SALES"):
            rec_type = "INCOME"
        elif rec_type in ("DEBIT", "COST", "SPEND"):
            rec_type = "EXPENSE"
        if rec_type not in ("INCOME", "EXPENSE"):
            errors.append("Record type must be INCOME or EXPENSE.")
            confidence = "low"
        amt = _parse_amount(pick("amount", "total", "value"))
        tax = _parse_amount(pick("tax_amount", "tax", "gst")) or Decimal("0")
        category = pick("category", "head", "account") or "General"
        desc = pick("description", "notes", "narration", "memo")
        rec_date = pick("record_date", "date")
        if amt is None or amt <= 0:
            errors.append("Amount must be greater than 0.")
            confidence = "low"
        fields = {
            "record_type": rec_type,
            "category": category,
            "amount": float(amt) if amt is not None else 0.0,
            "tax_amount": float(tax),
            "description": desc,
            "record_date": rec_date,
        }

    return {
        "source_ref": source_ref,
        "fields": fields,
        "confidence": confidence,
        "validation_errors": errors,
        "exclude": bool(errors),
        "duplicate_status": "none",
        "duplicate_note": "",
    }


def _extract_rows_from_unstructured_text(text: str, target_type: str, source_prefix: str) -> list[dict[str, Any]]:
    """Heuristic structured extraction from PDF/OCR/pasted text lines."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []

    # If text looks like CSV/TSV with header row, parse as tabular!
    first = lines[0]
    if ("," in first or "\t" in first) and any(h in first.lower() for h in ("name", "email", "amount", "customer", "category", "record_type")):
        delim = "\t" if "\t" in first else ","
        reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delim)
        rows = []
        for idx, r in enumerate(reader, start=2):
            if len(rows) >= MAX_IMPORT_ROWS:
                break
            rows.append(_normalize_tabular_row(r, target_type, f"{source_prefix} Row {idx}"))
        if rows:
            return rows

    rows: list[dict[str, Any]] = []
    for idx, line in enumerate(lines[:MAX_IMPORT_ROWS], start=1):
        emails = EMAIL_RE.findall(line)
        phones = PHONE_RE.findall(line)
        dates = DATE_RE.findall(line)
        amounts = AMOUNT_RE.findall(line)

        if target_type in ("customers", "leads"):
            if not emails and not phones and len(line) < 4:
                continue
            email = normalize_email(emails[0]) if emails else ""
            phone = phones[0].strip() if phones else ""
            name_part = line
            if email:
                name_part = name_part.replace(emails[0], "")
            if phone:
                name_part = name_part.replace(phone, "")
            parts = [p.strip(" -|,;:") for p in re.split(r"[,|\t—–-]{1,}", name_part) if p.strip(" -|,;:")]
            name = parts[0] if parts else (email.split("@")[0] if email else line[:60])
            company = parts[1] if len(parts) > 1 else ""
            raw = {"name": name, "company": company, "email": email, "phone": phone}
            if target_type == "leads" and amounts:
                raw["est_value"] = amounts[-1]
            row = _normalize_tabular_row(raw, target_type, f"{source_prefix} Line {idx}")
            row["confidence"] = "medium" if (email or phone) else "low"
            rows.append(row)
        elif target_type == "invoices":
            amt = _parse_amount(amounts[-1]) if amounts else None
            if amt is None or amt <= 0:
                continue
            cust = re.sub(AMOUNT_RE, "", line).strip(" -|,;:")[:80] or "Extracted Customer"
            raw = {"customer_name": cust, "amount": str(amt), "due_date": dates[0] if dates else ""}
            row = _normalize_tabular_row(raw, target_type, f"{source_prefix} Line {idx}")
            row["confidence"] = "medium"
            rows.append(row)
        else:  # finance_records
            amt = _parse_amount(amounts[-1]) if amounts else None
            if amt is None or amt <= 0:
                continue
            low_l = line.lower()
            rtype = "EXPENSE" if any(w in low_l for w in ("expense", "paid", "cost", "rent", "salary", "debit", "bill")) else "INCOME"
            raw = {
                "record_type": rtype,
                "category": "Imported Entry",
                "amount": str(amt),
                "description": line[:160],
                "record_date": dates[0] if dates else "",
            }
            row = _normalize_tabular_row(raw, target_type, f"{source_prefix} Line {idx}")
            row["confidence"] = "medium"
            rows.append(row)
    return rows


def extract_preview_rows(
    *,
    target_type: str,
    filename: str = "",
    file_bytes: bytes | None = None,
    pasted_text: str = "",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse uploaded file or pasted text into preview rows without saving to business tables."""
    if target_type not in VALID_TARGETS:
        raise ValueError(f"Unsupported import target '{target_type}'.")

    meta: dict[str, Any] = {"extraction_method": "text", "warnings": [], "truncated": False}
    rows: list[dict[str, Any]] = []

    if file_bytes is not None:
        ok, msg, ext = validate_import_file(filename, file_bytes)
        if not ok:
            raise ValueError(msg)

        if ext == ".csv":
            meta["extraction_method"] = "csv"
            text = file_bytes.decode("utf-8-sig", errors="replace")
            reader = csv.DictReader(io.StringIO(text))
            for idx, r in enumerate(reader, start=2):
                if len(rows) >= MAX_IMPORT_ROWS:
                    meta["truncated"] = True
                    meta["warnings"].append(f"Preview capped at {MAX_IMPORT_ROWS} rows per batch.")
                    break
                rows.append(_normalize_tabular_row(r, target_type, f"CSV Row {idx}"))
        elif ext == ".xlsx":
            meta["extraction_method"] = "xlsx"
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
            ws = wb.active
            headers: list[str] = []
            for r_idx, row_vals in enumerate(ws.iter_rows(values_only=True), start=1):
                if r_idx == 1:
                    headers = [str(c or f"col_{i}").strip() for i, c in enumerate(row_vals)]
                    continue
                if not any(v is not None and str(v).strip() for v in row_vals):
                    continue
                if len(rows) >= MAX_IMPORT_ROWS:
                    meta["truncated"] = True
                    meta["warnings"].append(f"Preview capped at {MAX_IMPORT_ROWS} rows per batch.")
                    break
                raw_map = {headers[i]: row_vals[i] for i in range(min(len(headers), len(row_vals)))}
                rows.append(_normalize_tabular_row(raw_map, target_type, f"Sheet Row {r_idx}"))
            wb.close()
        elif ext == ".pdf":
            pages = _extract_pdf_pages(file_bytes)
            methods = {m for _, _, m in pages}
            meta["extraction_method"] = ",".join(sorted(methods)) or "pdf_text"
            if "ocr_unavailable" in methods:
                meta["warnings"].append("Some scanned PDF pages had no selectable text and OCR could not extract text.")
            for src_ref, txt, _ in pages:
                if len(rows) >= MAX_IMPORT_ROWS:
                    meta["truncated"] = True
                    break
                rows.extend(_extract_rows_from_unstructured_text(txt, target_type, src_ref))
            rows = rows[:MAX_IMPORT_ROWS]
        elif ext in (".jpg", ".jpeg", ".png"):
            txt, ocr_ok = _ocr_image_bytes(file_bytes)
            meta["extraction_method"] = "ocr" if ocr_ok else "ocr_unavailable"
            if not ocr_ok:
                meta["warnings"].append("OCR engine is not installed on this server; please review or paste text manually.")
            rows = _extract_rows_from_unstructured_text(txt, target_type, filename)
        else:  # .txt
            meta["extraction_method"] = "text_file"
            txt = file_bytes.decode("utf-8-sig", errors="replace")
            rows = _extract_rows_from_unstructured_text(txt, target_type, filename)
    else:
        if not pasted_text.strip():
            raise ValueError("Provide a file or paste text to preview.")
        rows = _extract_rows_from_unstructured_text(pasted_text, target_type, "Pasted Text")

    for i, r in enumerate(rows):
        r["row_index"] = i
    return rows, meta


def annotate_duplicates(conn, org_id: int, target_type: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flag duplicates against existing workspace records and within the preview batch."""
    if target_type in ("customers", "leads"):
        existing_cust = {
            normalize_email(r["email"])
            for r in conn.execute("SELECT email FROM customers WHERE org_id = ? AND email != ''", (org_id,)).fetchall()
        }
        existing_leads = {
            normalize_email(r["email_normalized"] or (r["contact"] if "@" in str(r["contact"] or "") else ""))
            for r in conn.execute("SELECT contact, email_normalized FROM leads WHERE org_id = ?", (org_id,)).fetchall()
        }
        existing_leads.discard("")
        seen_in_batch: set[str] = set()
        same_set = existing_cust if target_type == "customers" else existing_leads
        other_set = existing_leads if target_type == "customers" else existing_cust
        other_label = "lead" if target_type == "customers" else "customer"

        for r in rows:
            em = normalize_email(r["fields"].get("email"))
            if not em:
                continue
            if em in same_set:
                r["duplicate_status"] = "existing_duplicate"
                r["duplicate_note"] = "This email already exists in this workspace."
                r["exclude"] = True
            elif em in seen_in_batch:
                r["duplicate_status"] = "batch_duplicate"
                r["duplicate_note"] = "Duplicate email within this import batch."
                r["exclude"] = True
            elif em in other_set:
                r["duplicate_status"] = "cross_type_match"
                r["duplicate_note"] = f"Email already exists as a {other_label} in this workspace."
            seen_in_batch.add(em)
    elif target_type == "finance_records":
        existing_fin = {
            (str(r["record_type"]).upper(), round(float(r["amount"]), 2), str(r["record_date"] or "")[:10], str(r["category"]).strip().lower())
            for r in conn.execute("SELECT record_type, amount, record_date, category FROM financial_records WHERE org_id = ?", (org_id,)).fetchall()
        }
        for r in rows:
            f = r["fields"]
            key = (str(f.get("record_type", "")).upper(), round(float(f.get("amount") or 0), 2), str(f.get("record_date") or "")[:10], str(f.get("category", "")).strip().lower())
            if key in existing_fin:
                r["duplicate_status"] = "existing_duplicate"
                r["duplicate_note"] = "Matching finance entry (same type, amount, date, and category) already exists."
    return rows
