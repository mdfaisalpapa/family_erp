# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import re
import frappe
from frappe.utils import flt

_AU_CC_DAY_AMT_RE = re.compile(
    r"^(?P<day>\d{2})\s+(?P<sign>[+-])?(?:₹|Rs\.?|INR)?\s*(?P<amt>[0-9,]+\.\d{2})$"
)
_AU_CC_MON_YR_DC_RE = re.compile(
    r"^(?P<mon>[A-Za-z]{3})\s+(?P<yr>\d{2})\s+(?P<dc>Dr|Cr)(?:\s+.*)?$",
    flags=re.IGNORECASE,
)
_AXIS_CC_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{2}/\d{2}/\d{4})\s+(?P<body>.+?)\s+(?P<amt>[0-9,]+\.\d{2})\s+(?P<dc>Dr|Cr)(?:\s+.*)?$",
    flags=re.IGNORECASE,
)
_AXIS_CC_CARD_NO_RE = re.compile(
    r"Card\s+No:\s*[0-9*X]*[*X]{4,}(\d{4,6})\b",
    flags=re.IGNORECASE,
)
_SC_CC_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{6})\s+(?P<body>.+?)(?:\s+(?P<ref>[0-9]{15,}))?(?:\s+(?P<rewards>-?\d+(?:\.\d+)?)\s+(?P<code>\d{3}))?\s+(?P<amt>[0-9,]+\.\d{2})(?:\s+(?P<cr>CR))?$",
    flags=re.IGNORECASE,
)
_SC_CC_BILLDESK_LINE_RE = re.compile(
    r"^(?P<date>\d{6})\s+(?P<ref>[0-9A-Z]+)\s*-\s*(?P<body>.+?)(?:\s+(?P<rewards>-?\d+(?:\.\d+)?)\s+(?P<code>\d{3}))?\s+(?P<amt>[0-9,]+\.\d{2})(?:\s+(?P<cr>CR))?$",
    flags=re.IGNORECASE,
)
_SC_CC_CARD_NO_RE = re.compile(
    r"(\d{6}[X*]{4,}(\d{4}))\b",
    flags=re.IGNORECASE,
)
_DBS_CC_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{2}-\d{2}-\d{4})\s+(?:(?P<ref>(?=[0-9A-Z\-/]*\d)[0-9A-Z\-/]{4,})\s+)?(?P<body>.+?)\s+(?P<amt>[0-9,]+\.\d{2})\s+(?P<dc>Cr|Dr)(?:\s+.*)?$",
    flags=re.IGNORECASE,
)
_CANARA_BANK_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{2}-[A-Za-z]{3}-\d{4})\s+(?:(?P<body>.*?)\s+)?(?P<amt>[\d,]+\.\d{2})\s+(?P<bal>[\d,]+\.\d{2})(?:\s*(?P<bal_dc>Cr|Dr))?$",
    flags=re.IGNORECASE,
)
_HDFC_BANK_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{2}/\d{2}/\d{4})\s+(?P<body>.+?)\s+(?P<wd>-|[\d,]+\.\d{2})\s+(?P<dep>-|[\d,]+\.\d{2})\s+(?P<bal>[\d,]+\.\d{2})$"
)
_HDFC_BANK_SINGLE_AMT_RE = re.compile(
    r"^(?P<date>\d{2}/\d{2}/\d{4})\s+(?P<body>.+?)\s+(?P<amt>[\d,]+\.\d{2})\s+(?P<bal>[\d,]+\.\d{2})$"
)
_HDFC_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{2}/\d{2}/\d{4})\|\s*(?P<time>\d{2}:\d{2})\s+(?P<body>.+?)\s+(?:(?P<sign>[+-])\s*)?C\s*(?P<amt>[0-9,]+(?:\.[0-9]{1,2})?)\s+[a-zA-Z0-9]+$"
)
_KOTAK_CC_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{2}-[A-Za-z]{3}-\d{4})\s+(?P<body>.+?)\s+(?P<amt>[0-9,]+\.\d{2})(?:\s+(?P<cr>Cr))?$",
    flags=re.IGNORECASE,
)
_SBI_CC_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{2}\s+[A-Za-z]{3}\s+\d{2})\s+(?P<body>.+?)\s+(?P<amt>[0-9,]+\.\d{2})\s+(?P<dc>[CD])(?:\s+.*)?$"
)


def _helpers():
	from family_erp.tasks.email_statements import (
		_SectionRuleProxy,
		_clean_hdfc_body,
		_detect_page_account_suffix,
		_effective_section_filter,
		_is_interest_or_charge_row,
		_parse_amount_val,
		_parse_date_val,
	)
	return _clean_hdfc_body, _detect_page_account_suffix, _effective_section_filter, _is_interest_or_charge_row, _parse_amount_val, _parse_date_val, _SectionRuleProxy


def _extract_hdfc_cc_rows(pages_text, rule, mappings, meta=None):
    _clean_hdfc_body, _detect_page_account_suffix, _effective_section_filter, _is_interest_or_charge_row, _parse_amount_val, _parse_date_val, _SectionRuleProxy = _helpers()
    debit_type = (getattr(rule, "debit_tx_type", None) or "Expense").strip()
    credit_type = (getattr(rule, "credit_tx_type", None) or "Income").strip()
    date_fmt = getattr(rule, "date_format", None) or "auto"
    current_suffix = None
    detected_suffixes = []
    extracted = []

    for page_txt in pages_text or []:
        if not page_txt or not page_txt.strip():
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                current_suffix = detected
        if mappings and current_suffix is None:
            continue

        override = mappings.get(current_suffix) if (mappings and current_suffix) else None
        if override and override.get("skip"):
            continue
        eff_rule = _SectionRuleProxy(rule, override) if override else rule

        lines = [ln.strip() for ln in page_txt.splitlines() if ln.strip()]
        idx = 0
        while idx < len(lines):
            ln = lines[idx]
            m = _HDFC_TX_LINE_RE.match(ln)
            if m:
                raw_dt = m.group("date")
                try:
                    tx_dt = _parse_date_val(raw_dt, date_fmt)
                except Exception:
                    idx += 1
                    continue
                amt = _parse_amount_val(m.group("amt"))
                if amt is None or amt <= 0:
                    idx += 1
                    continue
                body = _clean_hdfc_body(m.group("body"))
                # Collect trailing continuation fragment if next line is an un-prefixed ref/suffix fragment
                if idx + 1 < len(lines):
                    nxt = lines[idx + 1]
                    if not _HDFC_TX_LINE_RE.match(nxt) and not re.match(r"^[A-Z]{2,}[A-Z0-9\-_/\s]*\(Ref#\s*$", nxt) and not any(h in nxt.upper() for h in ("TRANSACTIONS TOTAL", "REWARDS PROGRAM", "GST SUMMARY", "IMPORTANT INFORMATION", "OFFERS ON YOUR CARD", "PAGE ")):
                        if re.match(r"^[A-Za-z0-9_.-]+\)?$", nxt) or nxt.endswith(")"):
                            body = f"{body} {nxt}".strip()
                            idx += 1
                # If the line immediately above this tx was a wrapped description/ref fragment belonging to the PREVIOUS tx,
                # attach it to extracted[-1] instead of bleeding it into the current tx.
                if extracted and idx > 0:
                    prev = lines[idx - 1]
                    is_prev_fragment = (
                        not _HDFC_TX_LINE_RE.match(prev)
                        and not prev.startswith("Page ")
                        and "CKYC ID" not in prev
                        and not any(
                            h in prev.upper()
                            for h in (
                                "TRANSACTIONS TOTAL", "REWARDS PROGRAM", "GST SUMMARY",
                                "IMPORTANT INFORMATION", "OFFERS ON YOUR CARD", "DATE & TIME",
                                "PAYMENTS/CREDITS", "STATEMENT", "ACCOUNT", "CREDIT LIMIT",
                                "PAYMENT DUE", "MINIMUM", "CUSTOMER", "SUMMARY", "ADDRESS",
                                "EMAIL", "MOBILE", "TOTAL AMOUNT", "CARD NUMBER", "OPENING BALANCE",
                            )
                        )
                        and not (prev.isupper() and len(prev.split()) <= 5 and "(REF#" not in prev.upper())
                        and not (
                            "(REF#" not in prev.upper()
                            and bool(re.match(r"^[A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,3}$", prev))
                        )
                    )
                    if is_prev_fragment:
                        clean_prev = re.sub(r"\s+[+-]\s+\d+(?:\.\d+)?\s*$", "", prev).strip()
                        if clean_prev and clean_prev not in extracted[-1]["narration"]:
                            extracted[-1]["narration"] = f"{extracted[-1]['narration']} {clean_prev}"[:240]
                            ref_p = re.search(r"\(Ref#\s*([^)]+)\)", extracted[-1]["narration"], flags=re.IGNORECASE)
                            if ref_p:
                                extracted[-1]["reference_no"] = ref_p.group(1).strip()

                upper_body = body.upper()
                has_plus_prefix = bool(re.match(r"^\+\s+", body))
                has_debit_kw = any(k in upper_body for k in ("REVERSAL", "FEE", "CHARGE"))
                is_credit = (
                    m.group("sign") == "+"
                    or has_plus_prefix
                    or (("BPPY PYMT" in upper_body or "CREDIT CARD PAYMENT" in upper_body) and not has_debit_kw)
                    or upper_body.startswith("REV ")
                    or upper_body.startswith("REF ")
                )
                tx_type = credit_type if is_credit else debit_type
                ref_m = re.search(r"\(Ref#\s*([^)]+)\)", body, flags=re.IGNORECASE)
                ref_no = ref_m.group(1).strip() if ref_m else ""
                item = {
                    "tx_date": tx_dt,
                    "value_date": tx_dt,
                    "tx_type": tx_type,
                    "amount": amt,
                    "narration": body[:240],
                    "reference_no": ref_no,
                    "balance_after": None,
                }
                if override:
                    item["target_account"] = override["target_account"]
                    if override.get("default_counter_account"):
                        item["suggested_account"] = override["default_counter_account"]
                extracted.append(item)
            idx += 1

    if _effective_section_filter(rule) == "Interest & Charges Only":
        extracted = [item for item in extracted if _is_interest_or_charge_row(item)]
    else:
        reward_row = _extract_hdfc_infinia_reward_row(pages_text, rule)
        if reward_row:
            extracted.append(reward_row)
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


def _extract_hdfc_infinia_reward_row(pages_text, rule):
    """Extract net HDFC Infinia Reward Points earned from page 1 summary as a staged Income row.

    Matches the Infinia statement layout:
        Statement Date 12 Dec, 2026
        Reward Points Opening Balance Feature + Bonus Reward Disbursed Adjusted/Lapsed
        12,815 Points Earned
        11,120 1,700 0 5
    """
    import frappe
    from datetime import datetime

    if not pages_text:
        return None
    rule_target = (getattr(rule, "target_account", None) or "").strip()
    rule_name = (getattr(rule, "name", None) or "").strip()
    if "infinia" not in rule_target.lower() and "infinia" not in rule_name.lower():
        return None
    company = (getattr(rule, "company", None) or "").strip()
    if not company:
        return None

    wallet_acct = frappe.db.get_value(
        "Account",
        {"company": company, "account_name": "Reward Points - HDFC Infinia", "disabled": 0},
        "name",
    )
    income_acct = frappe.db.get_value(
        "Account",
        {"company": company, "account_name": "Reward Points Earned", "disabled": 0},
        "name",
    )
    if not wallet_acct or not income_acct:
        return None

    first = pages_text[0] or ""
    lines = [ln.strip() for ln in first.splitlines() if ln.strip()]
    stmt_date = None
    for ln in lines:
        m_dt = re.search(r"Statement\s+Date\s+(\d{1,2}\s+[A-Za-z]{3},?\s+\d{4})", ln, flags=re.IGNORECASE)
        if m_dt:
            raw_d = m_dt.group(1).replace(",", "")
            try:
                stmt_date = datetime.strptime(raw_d, "%d %b %Y").date().isoformat()
            except Exception:
                pass
            break
    if not stmt_date:
        return None

    rp_idx = next((i for i, ln in enumerate(lines) if "REWARD POINTS" in ln.upper() and "OPENING BALANCE" in ln.upper()), None)
    if rp_idx is None:
        return None

    opening = earned = disbursed = lapsed = closing_opt = None
    for k in range(rp_idx + 1, min(rp_idx + 5, len(lines))):
        m_nums = re.match(r"^(-?[\d,]+)\s+(-?[\d,]+)\s+(-?[\d,]+)\s+(-?[\d,]+)(?:\s+(-?[\d,]+))?$", lines[k])
        if m_nums:
            opening, earned, disbursed, lapsed = (int(x.replace(",", "")) for x in m_nums.groups()[:4])
            if m_nums.group(5) is not None:
                closing_opt = int(m_nums.group(5).replace(",", ""))
            break
    if earned is None:
        return None

    net_points = earned - lapsed
    if net_points == 0:
        return None

    stmt_lbl = datetime.strptime(stmt_date, "%Y-%m-%d").strftime("%b %Y")
    detail = f"Earned {earned:,} - Adjusted/Lapsed {lapsed:,}" if lapsed else f"Earned {earned:,}"
    is_reversal = net_points < 0
    return {
        "tx_date": stmt_date,
        "value_date": stmt_date,
        "tx_type": "Expense" if is_reversal else "Income",
        "amount": float(abs(net_points)),
        "narration": f"HDFC Infinia Reward Points{' Reversal' if is_reversal else ''} ({stmt_lbl}): {detail} = {net_points:,} pts",
        "reference_no": f"INFINIA-RP-{stmt_date}",
        "balance_after": float(closing_opt if closing_opt is not None else (opening + earned - disbursed - lapsed)),
        "target_account": wallet_acct,
        "suggested_account": income_acct,
    }


def _extract_sbi_cc_rows(pages_text, rule, mappings, meta=None):
    _clean_hdfc_body, _detect_page_account_suffix, _effective_section_filter, _is_interest_or_charge_row, _parse_amount_val, _parse_date_val, _ = _helpers()
    from datetime import datetime

    date_fmt = getattr(rule, "date_format", "auto") or "auto"
    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    extracted = []
    detected_suffixes = []
    current_suffix = None

    for page_txt in (pages_text or []):
        if not page_txt or not page_txt.strip():
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                current_suffix = detected
        override = mappings.get(current_suffix) if (mappings and current_suffix) else None
        if override and override.get("skip"):
            continue

        for raw_ln in page_txt.splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            m = _SBI_CC_TX_LINE_RE.match(ln)
            if not m:
                continue
            raw_dt = m.group("date").strip()
            try:
                tx_dt = _parse_date_val(raw_dt, date_fmt)
            except Exception:
                try:
                    tx_dt = datetime.strptime(raw_dt, "%d %b %y").date().isoformat()
                except Exception:
                    continue
            amt = _parse_amount_val(m.group("amt"))
            if amt is None or amt <= 0:
                continue
            body = re.sub(r"\s+", " ", m.group("body")).strip()
            is_credit = m.group("dc").upper() == "C"
            tx_type = credit_type if is_credit else debit_type
            ref_m = re.search(r"\b([0-9A-Z]{16,})\b", body)
            ref_no = ref_m.group(1) if ref_m else ""
            item = {
                "tx_date": tx_dt,
                "value_date": tx_dt,
                "tx_type": tx_type,
                "amount": amt,
                "narration": body[:240],
                "reference_no": ref_no,
                "balance_after": None,
            }
            if override:
                item["target_account"] = override["target_account"]
                if override.get("default_counter_account"):
                    item["suggested_account"] = override["default_counter_account"]
            extracted.append(item)

    if _effective_section_filter(rule) == "Interest & Charges Only":
        extracted = [item for item in extracted if _is_interest_or_charge_row(item)]
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted



def _extract_au_cc_rows(pages_text, rule, mappings, meta=None):
    _clean_hdfc_body, _detect_page_account_suffix, _effective_section_filter, _is_interest_or_charge_row, _parse_amount_val, _parse_date_val, _ = _helpers()
    from datetime import datetime

    date_fmt = getattr(rule, "date_format", "auto") or "auto"
    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    extracted = []
    detected_suffixes = []
    current_suffix = None

    for page_txt in (pages_text or []):
        if not page_txt:
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                current_suffix = detected
        if "Your Transactions" not in page_txt:
            continue
        override = mappings.get(current_suffix) if (mappings and current_suffix) else None
        if override and override.get("skip"):
            continue

        tx_section = page_txt[page_txt.find("Your Transactions") + len("Your Transactions") :]
        lines = [ln.strip() for ln in tx_section.splitlines() if ln.strip()]
        idx = 0
        while idx + 2 < len(lines):
            ln = lines[idx]
            low = ln.lower()
            if low.startswith("subscribe for amazing") or low.startswith("reward points") or re.match(r"^page\s+\d+\s+of\s+\d+", low):
                break
            m_amt = _AU_CC_DAY_AMT_RE.match(lines[idx + 1])
            m_dc = _AU_CC_MON_YR_DC_RE.match(lines[idx + 2])
            if m_amt and m_dc:
                raw_dt = f"{m_amt.group('day')} {m_dc.group('mon')} {m_dc.group('yr')}"
                try:
                    tx_dt = _parse_date_val(raw_dt, date_fmt)
                except Exception:
                    try:
                        tx_dt = datetime.strptime(raw_dt, "%d %b %y").date().isoformat()
                    except Exception:
                        idx += 3
                        continue
                amt = _parse_amount_val(m_amt.group("amt"))
                if amt is not None and amt > 0:
                    is_credit = m_dc.group("dc").lower() == "cr" or m_amt.group("sign") == "+"
                    tx_type = credit_type if is_credit else debit_type
                    narration = re.sub(r"\s+", " ", ln).strip()
                    item = {
                        "tx_date": tx_dt,
                        "value_date": tx_dt,
                        "tx_type": tx_type,
                        "amount": amt,
                        "narration": narration[:240],
                        "reference_no": "",
                        "balance_after": None,
                    }
                    if override:
                        item["target_account"] = override["target_account"]
                        if override.get("default_counter_account"):
                            item["suggested_account"] = override["default_counter_account"]
                    extracted.append(item)
                idx += 3
                continue
            idx += 1

    if _effective_section_filter(rule) == "Interest & Charges Only":
        extracted = [item for item in extracted if _is_interest_or_charge_row(item)]
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted



def _extract_kotak_cc_rows(pages_text, rule, mappings, meta=None):
    _clean_hdfc_body, _detect_page_account_suffix, _effective_section_filter, _is_interest_or_charge_row, _parse_amount_val, _parse_date_val, _ = _helpers()
    from datetime import datetime

    date_fmt = getattr(rule, "date_format", "auto") or "auto"
    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    extracted = []
    detected_suffixes = []
    current_suffix = None
    in_credits_section = False

    for page_txt in (pages_text or []):
        if not page_txt or not page_txt.strip():
            continue
        if page_txt.lstrip().upper().startswith("MOST IMPORTANT TERMS"):
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                current_suffix = detected
        override = mappings.get(current_suffix) if (mappings and current_suffix) else None
        if override and override.get("skip"):
            continue

        for raw_ln in page_txt.splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            up = ln.upper()
            if up.startswith("PAYMENTS AND OTHER CREDITS"):
                in_credits_section = True
                continue
            if any(
                up.startswith(h)
                for h in (
                    "PURCHASES MADE IN THIS CYCLE",
                    "OTHER FEES",
                    "EMI ",
                    "CASH ADVANCE",
                    "DOMESTIC TRANSACTION",
                    "INTERNATIONAL TRANSACTION",
                    "FINANCE CHARGE",
                    "RETAIL TRANSACTION",
                    "TRANSACTIONS MADE",
                )
            ):
                in_credits_section = False
                continue
            if up.startswith("NEED QUICK ACCESS?") or up.startswith("MOST IMPORTANT TERMS"):
                break
            m = _KOTAK_CC_TX_LINE_RE.match(ln)
            if not m:
                continue
            raw_dt = m.group("date").strip()
            try:
                tx_dt = _parse_date_val(raw_dt, date_fmt)
            except Exception:
                try:
                    tx_dt = datetime.strptime(raw_dt, "%d-%b-%Y").date().isoformat()
                except Exception:
                    continue
            amt = _parse_amount_val(m.group("amt"))
            if amt is None or amt <= 0:
                continue
            body = re.sub(r"\s+", " ", m.group("body")).strip()
            is_credit = bool(m.group("cr")) or in_credits_section
            tx_type = credit_type if is_credit else debit_type
            ref_m = re.search(r"\b([0-9A-Z]{16,})\b", body)
            ref_no = ref_m.group(1) if ref_m else ""
            item = {
                "tx_date": tx_dt,
                "value_date": tx_dt,
                "tx_type": tx_type,
                "amount": amt,
                "narration": body[:240],
                "reference_no": ref_no,
                "balance_after": None,
            }
            if override:
                item["target_account"] = override["target_account"]
                if override.get("default_counter_account"):
                    item["suggested_account"] = override["default_counter_account"]
            extracted.append(item)

    if _effective_section_filter(rule) == "Interest & Charges Only":
        extracted = [item for item in extracted if _is_interest_or_charge_row(item)]
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted



def _extract_hdfc_bank_rows(pages_text, rule, mappings, meta=None):
    _clean_hdfc_body, _detect_page_account_suffix, _effective_section_filter, _is_interest_or_charge_row, _parse_amount_val, _parse_date_val, _ = _helpers()
    date_fmt = getattr(rule, "date_format", "auto") or "auto"
    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    extracted = []
    detected_suffixes = []
    current_suffix = None

    def _flush(item):
        if not item:
            return
        body = re.sub(r"\s+", " ", item["narration"]).strip()
        if not item["reference_no"]:
            ref_m = re.search(r"\bRef\s+([0-9A-Za-z-]+)\b", body, re.IGNORECASE)
            if ref_m:
                item["reference_no"] = ref_m.group(1)
        if not item["value_date"]:
            vdt_m = re.search(r"\bValue\s+Dt\s+(\d{2}/\d{2}/\d{4})\b", body, re.IGNORECASE)
            if vdt_m:
                try:
                    item["value_date"] = _parse_date_val(vdt_m.group(1), "DD/MM/YYYY")
                except Exception as exc:
                    frappe.logger("family_erp").warning(f"Could not parse bank value_date '{vdt_m.group(1)}': {exc}")
        if not item["value_date"]:
            item["value_date"] = item["tx_date"]
        item["narration"] = body[:240]
        extracted.append(item)

    in_table = False
    current_item = None
    prev_bal = None
    for page_txt in (pages_text or []):
        if not page_txt or not page_txt.strip():
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                if detected != current_suffix:
                    _flush(current_item)
                    current_item = None
                    prev_bal = None
                    in_table = False
                current_suffix = detected
        override = mappings.get(current_suffix) if (mappings and current_suffix) else None
        if override and override.get("skip"):
            continue

        for raw_ln in page_txt.splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            up = ln.upper()
            if up.startswith("TXN DATE") and "WITHDRAWALS" in up and "CLOSING BALANCE" in up:
                in_table = True
                continue
            if not in_table:
                continue
            if up.startswith("SUMMARY") or up.startswith("*** END OF STATEMENT"):
                _flush(current_item)
                current_item = None
                in_table = False
                break
            if up.startswith("PAGE ") or "STATEMENT OF ACCOUNT" in up or up.startswith("ACCOUNT NO"):
                continue

            m = _HDFC_BANK_TX_LINE_RE.match(ln)
            m_single = None if m else _HDFC_BANK_SINGLE_AMT_RE.match(ln)
            if m or m_single:
                _flush(current_item)
                current_item = None
                hit = m or m_single
                raw_dt = hit.group("date").strip()
                try:
                    tx_dt = _parse_date_val(raw_dt, "DD/MM/YYYY" if date_fmt == "auto" else date_fmt)
                except Exception:
                    continue
                bal = _parse_amount_val(hit.group("bal"))
                if m:
                    wd_s = m.group("wd").strip()
                    dep_s = m.group("dep").strip()
                    wd = 0.0 if wd_s == "-" else (_parse_amount_val(wd_s) or 0.0)
                    dep = 0.0 if dep_s == "-" else (_parse_amount_val(dep_s) or 0.0)
                    if wd <= 0 and dep <= 0:
                        continue
                    is_credit = dep > 0
                    amt = dep if is_credit else wd
                else:
                    amt = _parse_amount_val(m_single.group("amt")) or 0.0
                    if amt <= 0:
                        continue
                    if prev_bal is not None and bal is not None:
                        delta = bal - prev_bal
                        if abs(abs(delta) - amt) > 0.05:
                            frappe.logger("family_erp").warning(
                                f"HDFC Bank balance delta mismatch on {tx_dt}: prev={prev_bal}, amt={amt}, bal={bal}"
                            )
                        is_credit = delta >= 0
                    else:
                        frappe.logger("family_erp").warning(
                            f"HDFC Bank single-amount row on {tx_dt} (amt={amt}) missing prev balance; defaulting to debit"
                        )
                        is_credit = False
                if bal is not None:
                    prev_bal = bal
                current_item = {
                    "tx_date": tx_dt,
                    "value_date": None,
                    "tx_type": credit_type if is_credit else debit_type,
                    "amount": amt,
                    "narration": hit.group("body").strip(),
                    "reference_no": "",
                    "balance_after": bal,
                }
                if override:
                    current_item["target_account"] = override["target_account"]
                    if override.get("default_counter_account"):
                        current_item["suggested_account"] = override["default_counter_account"]
            elif current_item is not None:
                current_item["narration"] += " " + ln

    _flush(current_item)

    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


def _extract_canara_bank_rows(pages_text, rule, mappings, meta=None):
    _clean_hdfc_body, _detect_page_account_suffix, _effective_section_filter, _is_interest_or_charge_row, _parse_amount_val, _parse_date_val, _ = _helpers()
    from datetime import datetime

    def _parse_signed_bal(num_str, dc_str=None):
        val = _parse_amount_val(num_str)
        if val is None:
            return None
        dc = (dc_str or "").strip().lower()
        if dc == "dr":
            return -abs(val)
        if dc == "cr":
            return abs(val)
        return val

    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    detected_suffixes = []
    current_suffix = None
    in_table = False
    pending_narr = []
    current_item = None
    segments = []
    current_seg = {"opening_bal": None, "rows": []}

    header_noise_prefix = (
        "DATE PARTICULARS", "TXN DATE", "CHQ NO", "PAGE ",
        "STATEMENT FOR", "BRANCH :", "IFSC :", "ACCOUNT NO", "CUSTOMER ID",
    )
    header_noise_sub = ("OPENING BALANCE", "CANARA BANK", "DISCLAIMER", "E-PASS SHEET")

    def _flush_item():
        nonlocal current_item
        if current_item:
            current_item["narration"] = re.sub(r"\s+", " ", current_item["narration"]).strip()[:240]
            current_seg["rows"].append(current_item)
            current_item = None

    def _flush_seg():
        nonlocal current_seg
        _flush_item()
        if current_seg["rows"]:
            segments.append(current_seg)
        current_seg = {"opening_bal": None, "rows": []}

    for page_txt in (pages_text or []):
        if not page_txt or not page_txt.strip():
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                if detected != current_suffix:
                    _flush_seg()
                    pending_narr = []
                    in_table = False
                current_suffix = detected
        override = mappings.get(current_suffix) if (mappings and current_suffix) else None
        if override and override.get("skip"):
            continue

        for raw_ln in page_txt.splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            up = ln.upper()
            if up.startswith("OPENING BALANCE "):
                m_ob = re.search(r"([\d,]+\.\d{2})(?:\s*(Cr|Dr))?", ln, re.IGNORECASE)
                if m_ob and current_seg["opening_bal"] is None:
                    current_seg["opening_bal"] = _parse_signed_bal(m_ob.group(1), m_ob.group(2))
                in_table = True
                continue
            if not in_table:
                continue
            if up.startswith("OPENING BALANCE:") or up.startswith("CLOSING BALANCE:") or "END OF STATEMENT" in up:
                _flush_item()
                break

            m = _CANARA_BANK_TX_LINE_RE.match(ln)
            if m:
                _flush_item()
                raw_dt = m.group("date").strip()
                try:
                    tx_dt = datetime.strptime(raw_dt, "%d-%b-%Y").date().isoformat()
                except Exception:
                    pending_narr = []
                    continue
                amt = _parse_amount_val(m.group("amt")) or 0.0
                bal = _parse_signed_bal(m.group("bal"), m.group("bal_dc"))
                if amt <= 0:
                    pending_narr = []
                    continue
                narr_parts = pending_narr + ([m.group("body").strip()] if m.group("body") else [])
                pending_narr = []
                current_item = {
                    "tx_date": tx_dt,
                    "value_date": tx_dt,
                    "tx_type": debit_type,
                    "amount": amt,
                    "narration": " ".join(narr_parts),
                    "reference_no": "",
                    "balance_after": bal,
                }
                if override:
                    current_item["target_account"] = override["target_account"]
                    if override.get("default_counter_account"):
                        current_item["suggested_account"] = override["default_counter_account"]
            else:
                if any(up.startswith(h) for h in header_noise_prefix) or any(h in up for h in header_noise_sub):
                    continue
                if current_item is not None:
                    current_item["narration"] += " " + ln
                else:
                    pending_narr.append(ln)

    _flush_seg()

    extracted = []
    for seg in segments:
        rows = seg["rows"]
        opening_bal = seg["opening_bal"]
        is_descending = len(rows) >= 2 and rows[0]["tx_date"] > rows[-1]["tx_date"]
        ordered = list(reversed(rows)) if is_descending else rows
        prev_bal = None if is_descending else opening_bal
        for item in ordered:
            amt = item["amount"]
            bal = item["balance_after"]
            if prev_bal is not None and bal is not None:
                delta = bal - prev_bal
                if abs(abs(delta) - amt) > 0.05:
                    frappe.logger("family_erp").warning(
                        f"Canara Bank balance delta mismatch on {item['tx_date']}: prev={prev_bal}, amt={amt}, bal={bal}"
                    )
                is_credit = delta >= 0
            else:
                frappe.logger("family_erp").warning(
                    f"Canara Bank row on {item['tx_date']} (amt={amt}) missing previous balance; defaulting to debit"
                )
                is_credit = False
            item["tx_type"] = credit_type if is_credit else debit_type
            if bal is not None:
                prev_bal = bal
        extracted.extend(ordered)

    if _effective_section_filter(rule) == "Interest & Charges Only":
        extracted = [item for item in extracted if _is_interest_or_charge_row(item)]
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


def _extract_axis_cc_rows(pages_text, rule, mappings, meta=None):
    _clean_hdfc_body, _detect_page_account_suffix, _effective_section_filter, _is_interest_or_charge_row, _parse_amount_val, _parse_date_val, _ = _helpers()
    from datetime import datetime

    date_fmt = getattr(rule, "date_format", "auto") or "auto"
    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    extracted = []
    detected_suffixes = []
    current_suffix = None
    in_table = False
    current_item = None

    stop_prefixes = (
        "**** END OF STATEMENT",
        "END OF STATEMENT",
        "CASHBACK DETAILS",
        "IMPORTANT MESSAGE",
        "CONTACT US",
        "SCHEDULE OF CHARGES",
        "FINANCE CHARGE CALCULATION",
    )
    page_break_prefixes = ("PAGE :",)
    header_skip = ("DATE TRANSACTION", "TRANSACTION DETAILS", "MERCHANT CATEGORY", "CARD NO:")

    def _flush():
        nonlocal current_item
        if not current_item:
            return
        body = re.sub(r"\s+", " ", current_item["narration"]).strip()
        ref_no = current_item.get("reference_no") or ""
        if not ref_no:
            m_bbps = re.search(r"BBPS\s+PAYMENT\s+RECEIVED\s*-\s*([0-9A-Z]+)", body, flags=re.IGNORECASE)
            if m_bbps:
                ref_no = m_bbps.group(1)
            else:
                m_cradj = re.search(r"UPICC/CRADJ/([0-9A-Z]+)/", body, flags=re.IGNORECASE)
                if m_cradj:
                    ref_no = m_cradj.group(1)
                else:
                    m_ref = re.search(r"\b(?=[0-9A-Z]*\d)[0-9A-Z]{16,}\b", body)
                    if m_ref:
                        ref_no = m_ref.group(0)
        current_item["narration"] = body[:240]
        current_item["reference_no"] = ref_no
        extracted.append(current_item)
        current_item = None

    for page_txt in (pages_text or []):
        if not page_txt or not page_txt.strip():
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings and current_suffix is None:
                current_suffix = detected

        for raw_ln in page_txt.splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            up = ln.upper()
            if "TRANSACTION DETAILS" in up and "AMOUNT" in up:
                in_table = True
                continue
            if any(up.startswith(p) for p in page_break_prefixes):
                _flush()
                break
            if any(up.startswith(p) for p in stop_prefixes):
                _flush()
                in_table = False
                continue

            m_card = _AXIS_CC_CARD_NO_RE.search(ln)
            if m_card:
                _flush()
                suf = m_card.group(1).upper()
                if suf not in detected_suffixes:
                    detected_suffixes.append(suf)
                if mappings:
                    current_suffix = suf
                continue

            if not in_table:
                continue

            override = mappings.get(current_suffix) if (mappings and current_suffix) else None
            if override and override.get("skip"):
                continue

            m = _AXIS_CC_TX_LINE_RE.match(ln)
            if m:
                _flush()
                raw_dt = m.group("date").strip()
                try:
                    tx_dt = _parse_date_val(raw_dt, "DD/MM/YYYY" if date_fmt == "auto" else date_fmt)
                except Exception:
                    try:
                        tx_dt = datetime.strptime(raw_dt, "%d/%m/%Y").date().isoformat()
                    except Exception:
                        continue
                amt = _parse_amount_val(m.group("amt"))
                if amt is None or amt <= 0:
                    continue
                body = re.sub(r"\s+", " ", m.group("body")).strip()
                is_credit = m.group("dc").lower() == "cr"
                current_item = {
                    "tx_date": tx_dt,
                    "value_date": tx_dt,
                    "tx_type": credit_type if is_credit else debit_type,
                    "amount": amt,
                    "narration": body,
                    "reference_no": "",
                    "balance_after": None,
                }
                if override:
                    current_item["target_account"] = override["target_account"]
                    if override.get("default_counter_account"):
                        current_item["suggested_account"] = override["default_counter_account"]
            elif current_item is not None and not any(up.startswith(h) for h in header_skip):
                current_item["narration"] += " " + ln

    _flush()

    if _effective_section_filter(rule) == "Interest & Charges Only":
        extracted = [item for item in extracted if _is_interest_or_charge_row(item)]
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


def _extract_sc_cc_rows(pages_text, rule, mappings, meta=None):
    _clean_hdfc_body, _detect_page_account_suffix, _effective_section_filter, _is_interest_or_charge_row, _parse_amount_val, _parse_date_val, _ = _helpers()
    from datetime import datetime

    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    extracted = []
    detected_suffixes = []
    current_suffix = None
    in_table = False

    stop_prefixes = (
        "REWARDS POINTS SUMMARY",
        "TOTAL PAYMENT DUE",
        "DISCLAIMER",
        "MOST IMPORTANT TERMS",
    )
    cont_skip_markers = (
        "REWARDS INTERNATIONAL",
        "DATE DESCRIPTION",
        "EARNED AMOUNT",
        "PAGE ",
        "STATEMENT DATE",
        "CREDIT LIMIT",
        "STANDARD CHARTERED",
        "CARD NUMBER",
        "CUSTOMER CARE",
    )

    for page_txt in (pages_text or []):
        if not page_txt or not page_txt.strip():
            continue
        lines = [ln.strip() for ln in page_txt.splitlines() if ln.strip()]
        idx = 0
        while idx < len(lines):
            ln = lines[idx]
            up = ln.upper()
            if any(up.startswith(p) for p in stop_prefixes):
                in_table = False
                break
            if "DATE DESCRIPTION" in up and "AMOUNT (INR)" in up:
                in_table = True
                idx += 1
                continue
            m_card = _SC_CC_CARD_NO_RE.search(ln)
            if m_card and ("MASTERCARD" in up or "VISA" in up or "SUPER VALUE" in up or "ULTIMATE" in up or "PLATINUM" in up or "SMART" in up or "REWARDS" in up):
                suf = m_card.group(2).upper()
                if suf not in detected_suffixes:
                    detected_suffixes.append(suf)
                if mappings:
                    current_suffix = suf
                idx += 1
                continue
            if not in_table:
                idx += 1
                continue

            override = mappings.get(current_suffix) if (mappings and current_suffix) else None
            if override and override.get("skip"):
                idx += 1
                continue

            m = _SC_CC_TX_LINE_RE.match(ln)
            is_billdesk = False
            if not m:
                m = _SC_CC_BILLDESK_LINE_RE.match(ln)
                is_billdesk = bool(m)
            if m:
                raw_dt = m.group("date").strip()
                try:
                    tx_dt = datetime.strptime(raw_dt, "%d%m%y").date().isoformat()
                except Exception:
                    idx += 1
                    continue
                amt = _parse_amount_val(m.group("amt"))
                if amt is None or amt <= 0:
                    idx += 1
                    continue
                ref_no = (m.group("ref") or "").strip()
                body = re.sub(r"\s+", " ", (m.group("body") or "")).strip()
                if is_billdesk and ref_no:
                    body = f"{ref_no} - {body}"
                # Attach single-line wrapped continuation (e.g. "CHENNAI", "Payment")
                if idx + 1 < len(lines):
                    nxt = lines[idx + 1]
                    nxt_up = nxt.upper()
                    if (
                        not _SC_CC_TX_LINE_RE.match(nxt)
                        and not _SC_CC_BILLDESK_LINE_RE.match(nxt)
                        and not _SC_CC_CARD_NO_RE.search(nxt)
                        and not any(nxt_up.startswith(p) for p in stop_prefixes)
                        and not any(mk in nxt_up for mk in cont_skip_markers)
                    ):
                        body = f"{body} {nxt}".strip()
                        idx += 1
                body_up = body.upper()
                is_credit = bool(m.group("cr")) or (
                    "BILL DESK PAYMENT" in body_up
                    and not any(bad in body_up for bad in ("FEE", "CHARGE", "REVERSAL", "GST"))
                )
                tx_type = credit_type if is_credit else debit_type
                item = {
                    "tx_date": tx_dt,
                    "value_date": tx_dt,
                    "tx_type": tx_type,
                    "amount": amt,
                    "narration": body[:240],
                    "reference_no": ref_no,
                    "balance_after": None,
                }
                if override:
                    item["target_account"] = override["target_account"]
                    if override.get("default_counter_account"):
                        item["suggested_account"] = override["default_counter_account"]
                extracted.append(item)
            idx += 1

    if _effective_section_filter(rule) == "Interest & Charges Only":
        extracted = [item for item in extracted if _is_interest_or_charge_row(item)]
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


def _extract_dbs_cc_rows(pages_text, rule, mappings, meta=None):
    _clean_hdfc_body, _detect_page_account_suffix, _effective_section_filter, _is_interest_or_charge_row, _parse_amount_val, _parse_date_val, _ = _helpers()
    from datetime import datetime

    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    extracted = []
    detected_suffixes = []
    current_suffix = None
    in_table = False
    current_item = None

    stop_prefixes = (
        "DOWNLOAD NOW",
        "NEVER SHARE YOUR CARD",
        "IN CASE OF A NO COST",
        "OUR 24*7 CUSTOMER CARE",
    )
    header_skip = ("PAGE ", "DATE TRANSACTION ID", "STATEMENT DATE", "DBS BANK", "CREDIT LIMIT")

    def _flush():
        nonlocal current_item
        if current_item:
            current_item["narration"] = re.sub(r"\s+", " ", current_item["narration"]).strip()[:240]
            extracted.append(current_item)
            current_item = None

    for page_txt in (pages_text or []):
        if not page_txt or not page_txt.strip():
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                if detected != current_suffix:
                    _flush()
                current_suffix = detected
        override = mappings.get(current_suffix) if (mappings and current_suffix) else None
        if override and override.get("skip"):
            continue

        for raw_ln in page_txt.splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            up = ln.upper()
            if (
                "DOMESTIC TRANSACTIONS" in up
                or "INTERNATIONAL TRANSACTIONS" in up
                or ("DATE TRANSACTION ID" in up and "AMOUNT IN INR" in up)
            ):
                _flush()
                in_table = True
                continue
            if not in_table:
                continue
            if any(up.startswith(p) for p in stop_prefixes):
                _flush()
                # Stop reading rest of this page's footer without killing in_table for subsequent pages
                break
            m = _DBS_CC_TX_LINE_RE.match(ln)
            if m:
                _flush()
                raw_dt = m.group("date").strip()
                try:
                    tx_dt = datetime.strptime(raw_dt, "%d-%m-%Y").date().isoformat()
                except Exception:
                    continue
                amt = _parse_amount_val(m.group("amt"))
                if amt is None or amt <= 0:
                    continue
                body = re.sub(r"\s+", " ", m.group("body")).strip()
                ref_no = (m.group("ref") or "").strip()
                is_credit = m.group("dc").lower() == "cr"
                current_item = {
                    "tx_date": tx_dt,
                    "value_date": tx_dt,
                    "tx_type": credit_type if is_credit else debit_type,
                    "amount": amt,
                    "narration": body,
                    "reference_no": ref_no,
                    "balance_after": None,
                }
                if override:
                    current_item["target_account"] = override["target_account"]
                    if override.get("default_counter_account"):
                        current_item["suggested_account"] = override["default_counter_account"]
            elif current_item is not None and not any(up.startswith(h) for h in header_skip):
                current_item["narration"] += " " + ln

    _flush()

    if _effective_section_filter(rule) == "Interest & Charges Only":
        extracted = [item for item in extracted if _is_interest_or_charge_row(item)]
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


_CC_DATE_TOKEN_RE = re.compile(
    r"\b(\d{1,2}\s+[A-Za-z]{3,9},?\s+\d{4}|\d{1,2}[-/][A-Za-z]{3}[-/]\d{4}|\d{1,2}[-/]\d{1,2}[-/]\d{4})\b"
)
_CC_AMT_TOKEN_RE = re.compile(r"(?:₹|INR|Rs\.?|`|C)?\s*([\d,]+\.\d{2}|[\d,]{3,})")


def _parse_cc_meta_date(raw):
    from datetime import datetime

    s = re.sub(r"\s+", " ", (raw or "").strip().replace(",", ""))
    if not s:
        return ""
    for fmt in ("%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%d/%b/%Y", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def _parse_cc_meta_amount(raw):
    s = (raw or "").replace(",", "").strip()
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def extract_cc_statement_meta(pages_text):
    """Extract Payment Due Date, Statement Date, and Total Amount Due from Indian Credit Card PDFs.

    Supports inline formats (DBS, Standard Chartered, Kotak, AU) and columnar next-line formats
    (HDFC Infinia / TATA Neu / RuPay, SBI CB / SimplyCLICK, Axis Airtel / MyZone).
    Returns dict `{statement_date, due_date, total_amount_due}` or None if nothing matched.
    """
    if not pages_text:
        return None
    head_text = "\n".join((pages_text or [])[:2])
    lines = [ln.strip() for ln in head_text.splitlines() if ln.strip()]
    stmt_date = ""
    due_date = ""
    total_due = None

    for i, ln in enumerate(lines):
        low = ln.lower()
        # 1. Statement / Billing Date (inline or columnar next-line, plus AU period-end fallback)
        if not stmt_date:
            m = re.search(
                r"(?:statement\s+date|billing\s+date|stmt\s+date|statement\s+cycle)\s*[:\-]?\s*(\d{1,2}\s+[A-Za-z]{3,9},?\s+\d{4}|\d{1,2}[-/][A-Za-z]{3}[-/]\d{4}|\d{1,2}[-/]\d{1,2}[-/]\d{4})",
                ln,
                flags=re.IGNORECASE,
            )
            if m:
                stmt_date = _parse_cc_meta_date(m.group(1))
            elif (
                re.search(r"\bstatement\s+date\s*$", ln, flags=re.IGNORECASE)
                and "after" not in low
                and "till" not in low
                and i + 1 < len(lines)
            ):
                nxt_dates = [_parse_cc_meta_date(x) for x in _CC_DATE_TOKEN_RE.findall(lines[i + 1])]
                nxt_dates = [d for d in nxt_dates if d]
                if nxt_dates:
                    stmt_date = nxt_dates[-1]
            else:
                m_au = re.search(
                    r"\(\s*\d{1,2}\s+[A-Za-z]{3,9}\s*[-–]\s*(\d{1,2}\s+[A-Za-z]{3,9},?\s+\d{4})\s*\)",
                    ln,
                )
                if m_au and "credit card ending" in low:
                    stmt_date = _parse_cc_meta_date(m_au.group(1))
        # Axis columnar: "Total Payment Due Minimum Payment Due Statement Period Payment Due Date Statement Generation Date"
        if "payment due date" in low and "statement generation date" in low and i + 1 < len(lines):
            nxt_dates = [_parse_cc_meta_date(x) for x in _CC_DATE_TOKEN_RE.findall(lines[i + 1])]
            nxt_dates = [d for d in nxt_dates if d]
            if len(nxt_dates) >= 2:
                if not due_date:
                    due_date = nxt_dates[-2]
                if not stmt_date:
                    stmt_date = nxt_dates[-1]
            stripped_line = _CC_DATE_TOKEN_RE.sub(" ", lines[i + 1])
            amts = _CC_AMT_TOKEN_RE.findall(stripped_line)
            if total_due is None and amts:
                total_due = _parse_cc_meta_amount(amts[0])
            continue

        # 2. Inline or next-line Due Date (DBS, SC, Kotak, AU, HDFC, SBI)
        if not due_date and "due date" in low:
            if any(skip in low for skip in ("report you", "grace days", "compounded", "levy of finance", "in good standing", "minimum amount due(")):
                continue
            m_inline = re.search(
                r"(?:payment\s+due\s+date|due\s+date)\s*[:\-]?\s*(\d{1,2}\s+[A-Za-z]{3,9},?\s+\d{4}|\d{1,2}[-/][A-Za-z]{3}[-/]\d{4}|\d{1,2}[-/]\d{1,2}[-/]\d{4})",
                ln,
                flags=re.IGNORECASE,
            )
            if m_inline:
                cand = _parse_cc_meta_date(m_inline.group(1))
                if cand:
                    due_date = cand
            elif i + 1 < len(lines):
                nxt_dates = [_parse_cc_meta_date(x) for x in _CC_DATE_TOKEN_RE.findall(lines[i + 1])]
                nxt_dates = [d for d in nxt_dates if d]
                if nxt_dates:
                    due_date = nxt_dates[-1]

        # 3. Total Amount / Payment Due
        if total_due is None:
            is_prev_total = bool(re.search(r"previous\s+total\s+(?:amount|payment)\s+due", ln, flags=re.IGNORECASE))
            m_amt = re.search(
                r"(?:total\s+amount\s+due|total\s+payment\s+due)(?:\s*\((?:tad|inr|`)\))?\s*[:\-]?\s*(?:₹|INR|Rs\.?|`|C)?\s*([\d,]+\.\d{2})",
                ln,
                flags=re.IGNORECASE,
            )
            if m_amt and not is_prev_total:
                total_due = _parse_cc_meta_amount(m_amt.group(1))
            elif (
                re.search(r"total\s+amount\s+due", ln, flags=re.IGNORECASE)
                and not is_prev_total
                and "avoid" not in low
                and "needs to be paid" not in low
            ):
                for j in range(i + 1, min(i + 3, len(lines))):
                    cand_ln = lines[j]
                    if re.search(r"total\s+amount\s+due|minimum|credit limit|received\s*\(", cand_ln, flags=re.IGNORECASE):
                        continue
                    amts = re.findall(r"(?:₹|INR|Rs\.?|`|C)?\s*([\d,]+\.\d{2})", cand_ln)
                    if amts:
                        total_due = _parse_cc_meta_amount(amts[-1])
                        break

    if not stmt_date and not due_date and total_due is None:
        return None
    return {
        "statement_date": stmt_date,
        "due_date": due_date,
        "total_amount_due": total_due,
    }
