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
	from family_erp.tasks.parsers.engine import extract_rows_by_key, register_post_hook

	register_post_hook("hdfc_infinia_rewards", _extract_hdfc_infinia_reward_row)
	return extract_rows_by_key("hdfc_cc_pdf", pages_text, rule, mappings, meta=meta, helpers=_helpers())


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
	from family_erp.tasks.parsers.engine import extract_rows_by_key

	return extract_rows_by_key("sbi_cc", pages_text, rule, mappings, meta=meta, helpers=_helpers())


def _extract_au_cc_rows(pages_text, rule, mappings, meta=None):
	from family_erp.tasks.parsers.engine import extract_rows_by_key

	return extract_rows_by_key("au_cc", pages_text, rule, mappings, meta=meta, helpers=_helpers())


def _extract_kotak_cc_rows(pages_text, rule, mappings, meta=None):
	from family_erp.tasks.parsers.engine import extract_rows_by_key

	return extract_rows_by_key("kotak_cc", pages_text, rule, mappings, meta=meta, helpers=_helpers())



def _extract_hdfc_bank_rows(pages_text, rule, mappings, meta=None):
	from family_erp.tasks.parsers.engine import extract_rows_by_key

	return extract_rows_by_key("hdfc_bank", pages_text, rule, mappings, meta=meta, helpers=_helpers())


def _extract_canara_bank_rows(pages_text, rule, mappings, meta=None):
	from family_erp.tasks.parsers.engine import extract_rows_by_key

	return extract_rows_by_key("canara_bank", pages_text, rule, mappings, meta=meta, helpers=_helpers())


def _extract_axis_cc_rows(pages_text, rule, mappings, meta=None):
	from family_erp.tasks.parsers.engine import extract_rows_by_key

	return extract_rows_by_key("axis_cc", pages_text, rule, mappings, meta=meta, helpers=_helpers())


def _extract_sc_cc_rows(pages_text, rule, mappings, meta=None):
	from family_erp.tasks.parsers.engine import extract_rows_by_key

	return extract_rows_by_key("sc_cc", pages_text, rule, mappings, meta=meta, helpers=_helpers())


def _extract_dbs_cc_rows(pages_text, rule, mappings, meta=None):
	from family_erp.tasks.parsers.engine import extract_rows_by_key

	return extract_rows_by_key("dbs_cc", pages_text, rule, mappings, meta=meta, helpers=_helpers())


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
	"""Extract Payment Due Date, Statement Date, and Total Amount Due via `_cc_meta.json`."""
	from family_erp.tasks.parsers.engine import extract_cc_meta_from_config

	return extract_cc_meta_from_config(pages_text)
