# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Lightweight metadata-only parser for standalone SBI Loan Account Statement PDFs.

Extracts Account Summary header fields (sanctioned amount, official outstanding,
official ROI, bank EMI, total/remaining tenure, open date, IFSC, branch email)
and interest rate-change history without posting any Journal Entries.
"""

from __future__ import annotations

import json
import os
import re


def loan_stmt_meta_key(company: str) -> str:
    return f"family_loan_stmt_meta::{company}"


MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 100


def _clean_float(raw: str | None) -> float:
    if not raw:
        return 0.0
    txt = str(raw).strip()
    stripped_cur = re.sub(r"^(?:₹|Rs\.?|INR)\s*", "", txt, flags=re.IGNORECASE).strip()
    neg = (
        txt.startswith("-")
        or stripped_cur.startswith("-")
        or (txt.startswith("(") and txt.endswith(")"))
        or (stripped_cur.startswith("(") and stripped_cur.endswith(")"))
    )
    s = re.sub(r"[^0-9.]", "", stripped_cur)
    if not s:
        return 0.0
    try:
        val = float(s)
        return -val if neg and val != 0 else val
    except ValueError:
        return 0.0


def _merge_rate_changes(existing: list[dict] | None, incoming: list[dict] | None) -> list[dict]:
    merged: dict[tuple[str, float, float], dict] = {}
    for rc in (existing or []) + (incoming or []):
        if not isinstance(rc, dict) or not rc.get("date"):
            continue
        key = (
            str(rc["date"]),
            round(float(rc.get("from_rate", 0.0)), 4),
            round(float(rc.get("to_rate", 0.0)), 4),
        )
        merged[key] = {"date": key[0], "from_rate": key[1], "to_rate": key[2]}
    return sorted(merged.values(), key=lambda x: x["date"], reverse=True)


def _dmy_to_iso(raw: str | None) -> str:
    if not raw:
        return ""
    import datetime

    m = re.match(r"^\s*(\d{2})[-/](\d{2})[-/](\d{4})\s*$", str(raw))
    if not m:
        return ""
    d, mo, y = (int(x) for x in m.groups())
    try:
        return datetime.date(y, mo, d).isoformat()
    except ValueError:
        return ""


def is_sbi_loan_statement_text(text: str) -> bool:
    """Return True if extracted PDF text looks like an SBI Loan Account Statement."""
    if not text:
        return False
    low = text.lower()
    has_sbi = "state bank of india" in low or "sbin0" in low
    has_loan_hdr = (
        "sanctioned amount" in low
        and ("remaining tenure" in low or "loan term" in low)
        and "rate of interest" in low
    )
    return has_sbi and has_loan_hdr


def parse_sbi_loan_summary(text: str, table_rows: list[list[str]] | None = None) -> dict:
    """Parse SBI Loan Account Statement header & rate-change history from raw PDF text/tables."""
    if not text:
        return {}

    def _find(pattern: str, flags: int = re.IGNORECASE) -> str:
        m = re.search(pattern, text, flags)
        return (m.group(1) or "").strip() if m else ""

    _cur_opt = r"(?:₹|Rs\.?|INR)?\s*"
    acct_no = _find(r"Account\s*No\s*:\s*(\d{6,})")
    as_on_raw = _find(r"Date\s+of\s+Statement\s*:\s*(\d{2}[-/]\d{2}[-/]\d{4})") or _find(
        r"As\s+on\s+(\d{2}[-/]\d{2}[-/]\d{4})"
    )
    sanctioned = _clean_float(_find(r"Sanctioned\s+Amount\s*:\s*" + _cur_opt + r"(-?[\d,]+\.\d{2}|-?[\d,]+)"))
    outstanding = _clean_float(_find(r"Outstanding\s+Amount\s*:\s*" + _cur_opt + r"(-?[\d,]+\.\d{2}|-?[\d,]+)"))
    roi = _clean_float(_find(r"Rate\s+of\s+Interest\s*:\s*(\d+(?:\.\d+)?)\s*%"))
    loan_term = int(_clean_float(_find(r"Loan\s+Term\s*:\s*(\d+)\s*Months?")))
    rem_tenure = int(_clean_float(_find(r"Remaining\s+Tenure\s*:\s*(\d+)\s*Months?")))
    bank_emi = _clean_float(_find(r"\bEMI\s*:\s*" + _cur_opt + r"(-?[\d,]+\.\d{2}|-?[\d,]+)"))
    open_date = _dmy_to_iso(_find(r"Account\s+open\s+Date\s*:\s*(\d{2}[-/]\d{2}[-/]\d{4})"))
    product = _find(r"Product\s*:\s*([A-Za-z0-9 &/-]+?)(?:\s{2,}|\n|$)")
    status = _find(r"Account\s*:\s*(Open|Closed|Inactive|NPA)")
    ownership = _find(r"Ownership\s*:\s*([A-Za-z0-9 &/-]+?)(?:\s{2,}|\n|$)")
    branch_code = _find(r"Branch\s+Code\s*:\s*(\d+)")
    branch_email = _find(r"Branch\s+Email\s*:\s*([^\s]+@[^\s]+)")
    ifsc = _find(r"IFSC\s+Code\s*:\s*([A-Z]{4}0[A-Z0-9]{6})")

    stmt_range = re.search(
        r"Statement\s*:\s*(\d{2}[-/]\d{2}[-/]\d{4})\s*to\s*(\d{2}[-/]\d{2}[-/]\d{4})",
        text,
        re.IGNORECASE,
    )
    stmt_from = _dmy_to_iso(stmt_range.group(1)) if stmt_range else ""
    stmt_to = _dmy_to_iso(stmt_range.group(2)) if stmt_range else ""

    # Parse rate-change events (prefer clean table rows when available, else fallback to text regex)
    rate_changes = []
    seen_rc = set()
    if table_rows:
        for row in table_rows:
            if not row or len(row) < 3:
                continue
            dt_raw = (row[0] or "").strip()
            det = re.sub(r"\s+", " ", (row[2] or "").strip())
            m = re.search(r"RATE\s+CHANGED\s+FM\s+(\d+(?:\.\d+)?)%\s+TO\s+(\d+(?:\.\d+)?)%", det, re.IGNORECASE)
            if m:
                iso_dt = _dmy_to_iso(dt_raw)
                frm = round(float(m.group(1)), 4)
                to = round(float(m.group(2)), 4)
                key = (iso_dt, frm, to)
                if iso_dt and key not in seen_rc:
                    seen_rc.add(key)
                    rate_changes.append({"date": iso_dt, "from_rate": frm, "to_rate": to})
    # Supplement table rows with text regex so partial table extraction doesn't drop rate changes
    for m in re.finditer(
        r"(\d{2}/\d{2}/\d{4})\s+\d{2}/\d{2}/\d{4}\s+RATE\s+CHANGED\s+FM\s+(\d+(?:\.\d+)?)%\s+TO\s*(?:[-\s]*)(\d+(?:\.\d+)?)%",
        text,
        re.IGNORECASE | re.DOTALL,
    ):
        iso_dt = _dmy_to_iso(m.group(1))
        frm = round(float(m.group(2)), 4)
        to = round(float(m.group(3)), 4)
        key = (iso_dt, frm, to)
        if iso_dt and key not in seen_rc:
            seen_rc.add(key)
            rate_changes.append({"date": iso_dt, "from_rate": frm, "to_rate": to})
    rate_changes.sort(key=lambda x: x["date"], reverse=True)

    return {
        "account_no": acct_no,
        "account_suffix": acct_no[-4:] if len(acct_no) >= 4 else acct_no,
        "as_on_date": _dmy_to_iso(as_on_raw),
        "sanctioned_amount": round(sanctioned, 2),
        "outstanding_amount": round(outstanding, 2),
        "annual_rate": round(roi, 4),
        "loan_term_months": loan_term,
        "remaining_tenure_months": rem_tenure,
        "bank_emi": round(bank_emi, 2),
        "open_date": open_date,
        "product": product,
        "status": status,
        "ownership": ownership,
        "branch_code": branch_code,
        "branch_email": branch_email,
        "ifsc": ifsc,
        "statement_from": stmt_from,
        "statement_to": stmt_to,
        "rate_changes": rate_changes,
    }


def _resolve_password_candidates(company: str | None = None, extra_passwords: list[str] | None = None) -> list[str]:
    import frappe
    from frappe.utils.password import get_decrypted_password

    candidates: list[str] = []
    for p in extra_passwords or []:
        if p and p not in candidates:
            candidates.append(p)
    if not company:
        return candidates
    filters = {"enabled": 1, "company": company}
    rules = frappe.get_all("Statement Email Rule", filters=filters, fields=["name", "rule_name"])
    # Prefer SBI rules first
    rules.sort(key=lambda r: (0 if "sbi" in (r.rule_name or "").lower() else 1, r.name))
    for r in rules:
        try:
            raw = get_decrypted_password("Statement Email Rule", r.name, "pdf_password", raise_exception=False)
        except Exception:
            raw = None
        if not raw:
            continue
        for token in str(raw).replace("\n", ",").split(","):
            tok = token.strip()
            if tok and tok not in candidates:
                candidates.append(tok)
    return candidates


def _resolve_liability_account_for_suffix(company: str, suffix: str) -> str:
    import frappe

    if not suffix:
        return ""
    rules = frappe.get_all(
        "Statement Email Rule",
        filters={"company": company, "enabled": 1},
        fields=["account_mappings"],
    )
    for r in rules:
        raw = (r.account_mappings or "").strip()
        if not raw:
            continue
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            lhs, rhs = line.split("=", 1)
            m_masked = re.search(r"[X*]{4,}(\d{4,6})\b", lhs, flags=re.IGNORECASE)
            lhs_clean = m_masked.group(1).upper() if m_masked else re.sub(r"[^0-9A-Za-z]", "", lhs).upper()
            if lhs_clean == suffix.upper():
                target = rhs.split("|", 1)[0].strip()
                if target and target.upper() != "SKIP":
                    return target
    return ""


def _resolve_local_path(file_path_or_url: str) -> str:
    import frappe

    if not file_path_or_url:
        return ""
    if os.path.isabs(file_path_or_url):
        cand = os.path.realpath(file_path_or_url)
    else:
        rel = file_path_or_url.lstrip("/")
        if rel.startswith("files/"):
            cand = os.path.realpath(frappe.get_site_path("public", rel))
        else:
            cand = os.path.realpath(frappe.get_site_path(rel))
    if not cand.lower().endswith(".pdf"):
        return ""
    allowed_roots = [
        os.path.realpath(frappe.get_site_path("private", "files")),
        os.path.realpath(frappe.get_site_path("public", "files")),
    ]
    if any(cand.startswith(root + os.sep) for root in allowed_roots) and os.path.isfile(cand):
        return cand
    return ""


def extract_and_save_sbi_loan_metadata(
    file_path_or_url: str,
    company: str = "Faisal Household",
    liability_account: str | None = None,
    passwords: list[str] | None = None,
    save: bool = True,
    commit: bool = False,
) -> dict:
    """Open an SBI Loan Statement PDF, extract summary metadata, and optionally persist it.

    Does NOT create or submit any Journal Entries or staged rows.
    """
    import frappe
    import pdfplumber
    from family_erp.api.portal_common import locked_update_default_json

    local_path = _resolve_local_path(file_path_or_url)
    if not local_path:
        return {"ok": False, "error": f"File not found: {file_path_or_url}"}
    if os.path.getsize(local_path) > MAX_PDF_BYTES:
        return {"ok": False, "error": f"PDF exceeds maximum allowed size ({MAX_PDF_BYTES // (1024 * 1024)} MB)"}

    pw_list = [""] + _resolve_password_candidates(company=company, extra_passwords=passwords)
    full_text = ""
    table_rows: list[list[str]] = []
    opened = False
    last_non_pw_err = ""
    for pw in pw_list:
        try:
            with pdfplumber.open(local_path, password=pw or None) as pdf:
                if len(pdf.pages) > MAX_PDF_PAGES:
                    return {"ok": False, "error": f"PDF exceeds maximum allowed page count ({MAX_PDF_PAGES})"}
                full_text = "\n".join((p.extract_text() or "") for p in pdf.pages)
                for p in pdf.pages:
                    for t in (p.extract_tables() or []):
                        table_rows.extend(t or [])
                opened = True
                break
        except Exception as exc:
            err_msg = str(exc).lower()
            is_pw_err = (
                "password" in err_msg
                or "encrypt" in err_msg
                or "decrypt" in err_msg
                or "pdfpasswordincorrect" in type(exc).__name__.lower()
            )
            if is_pw_err:
                continue
            last_non_pw_err = f"{type(exc).__name__}: {exc}"
            break

    if not opened:
        if last_non_pw_err:
            return {"ok": False, "error": f"Failed to read PDF: {last_non_pw_err}"}
        return {"ok": False, "error": "Could not decrypt PDF with available passwords"}
    if not is_sbi_loan_statement_text(full_text):
        return {"ok": False, "error": "PDF does not appear to be an SBI Loan Account Statement"}

    summary = parse_sbi_loan_summary(full_text, table_rows=table_rows)
    if not summary.get("account_no"):
        return {"ok": False, "error": "Could not find loan Account No in statement header"}

    acct = (liability_account or "").strip() or _resolve_liability_account_for_suffix(
        company, summary.get("account_suffix", "")
    )
    if not acct:
        return {
            "ok": False,
            "error": f"No mapped liability account found for suffix {summary.get('account_suffix')}",
            "summary": summary,
        }

    summary["liability_account"] = acct
    summary["source_file"] = os.path.basename(local_path)

    if save:
        key = loan_stmt_meta_key(company)

        def _updater(store):
            if not isinstance(store, dict):
                store = {}
            prev = store.get(acct) if isinstance(store.get(acct), dict) else {}
            prev_as_on = str(prev.get("as_on_date") or "")
            new_as_on = str(summary.get("as_on_date") or "")
            merged_rates = _merge_rate_changes(prev.get("rate_changes"), summary.get("rate_changes"))
            if prev_as_on and (not new_as_on or new_as_on < prev_as_on):
                # Keep newer snapshot balance/ROI; only merge rate-change history
                updated = dict(prev)
                updated["rate_changes"] = merged_rates
                store[acct] = updated
            else:
                updated = dict(summary)
                updated["rate_changes"] = merged_rates
                store[acct] = updated
            return store

        updated_store = locked_update_default_json(key, _updater, default=dict)
        summary = updated_store.get(acct, summary)
        if commit:
            frappe.db.commit()

    return {"ok": True, "liability_account": acct, "summary": summary}
