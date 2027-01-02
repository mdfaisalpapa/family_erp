# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Parser for HDFC Bank BillPay / SmartPay (hdfcbankbillpay@billdesk.in) emails.

Extracts:
- source_last4 (HDFC Debit Card ending XXXX)
- dest_last4 (Last 4 digits of Credit Card Number: XXXX)
- biller_name, amount, tx_date, reference_no

Only parses *processed successfully* notifications; declined, scheduled,
bill-presented, and new-biller emails are ignored.
"""

import datetime
import html
import re

_BILLPAY_SENDER_HINT = "hdfcbankbillpay@billdesk.in"
_SUCCESS_RE = re.compile(r"processed\s+successfully", re.I)
_IGNORE_RE = re.compile(
	r"\b(declined|failed|scheduled\s+for\s+automatic|new\s+biller\s+added|new\s+bill\s+presented)\b",
	re.I,
)
_BILLER_RE = re.compile(r"Biller\s+Name\s*:\s*([^\r\n]+?)(?=\s+(?:Registered\s+Mobile|Last\s+4|Bill\s+Amount|$))", re.I)
_DEBIT_LAST4_RE = re.compile(r"Debit\s+Card\s+ending\s+(\d{4})\b", re.I)
_CC_LAST4_RE = re.compile(r"Last\s+4\s+digits?\s+of\s+(?:primary\s+)?Credit\s+Card(?:\s+Number)?\s*:\s*(\d{4})\b", re.I)
_AMOUNT_RE = re.compile(r"Bill\s+Amount\s*\(Rs\.?\)\s*:\s*([\d,]+(?:\.\d{1,2})?)", re.I)
_DATE_RE = re.compile(r"Payment\s+Date\s*:\s*(\d{1,2})[-/\s]([A-Za-z]{3,9}|\d{1,2})[-/\s](20\d{2})", re.I)
_REF_RE = re.compile(r"Transaction\s+Reference\s+No\.?\s*:\s*([A-Z0-9]{6,40})", re.I)

_MONTHS = {
	"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
	"jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _strip_html(text):
	clean = re.sub(r"<style[^>]*>.*?</style>", " ", text or "", flags=re.S | re.I)
	clean = re.sub(r"<script[^>]*>.*?</script>", " ", clean, flags=re.S | re.I)
	clean = re.sub(r"<[^>]+>", " ", clean)
	return re.sub(r"\s+", " ", html.unescape(clean)).strip()


def _parse_date(day_s, mon_s, yr_s):
	try:
		day = int(day_s)
		yr = int(yr_s)
		if mon_s.isdigit():
			mon = int(mon_s)
		else:
			mon = _MONTHS.get(mon_s.strip().lower()[:3]) or _MONTHS.get(mon_s.strip().lower()[:4])
		if not mon:
			return ""
		return datetime.date(yr, mon, day).isoformat()
	except ValueError:
		return ""


def is_hdfc_billpay_message(subject="", from_address="", body=""):
	"""Return True if the email looks like an HDFC Bank BillPay / SmartPay notification."""
	subj = str(subject or "").lower()
	frm = str(from_address or "").lower()
	body_low = str(body or "").lower()
	if _BILLPAY_SENDER_HINT in frm or _BILLPAY_SENDER_HINT in body_low:
		return True
	if "billpay" in subj and ("hdfc" in body_low or "smartpay" in body_low or "billdesk" in body_low):
		return True
	return False


def parse_hdfc_billpay_email(subject="", body="", received_on=""):
	"""Parse a successful HDFC Bank BillPay / SmartPay notification.

	Returns dict `{tx_date, tx_type, amount, reference_no, biller_name, source_last4, dest_last4, narration, source_kind}`
	or None if the email is not a successful payment (e.g. declined/scheduled/new biller).
	"""
	subj = str(subject or "").strip()
	clean_body = _strip_html(body or "")
	combined = f"{subj}\n{clean_body}"

	if _IGNORE_RE.search(subj) or _IGNORE_RE.search(clean_body):
		return None
	if not _SUCCESS_RE.search(combined):
		return None

	ma = _AMOUNT_RE.search(clean_body)
	if not ma:
		return None
	try:
		amount = round(float(ma.group(1).replace(",", "")), 2)
	except ValueError:
		return None
	if amount <= 0:
		return None

	mb = _BILLER_RE.search(clean_body)
	biller = re.sub(r"\s+", " ", mb.group(1)).strip(" -_.,:") if mb else "HDFC BillPay"
	ms = _DEBIT_LAST4_RE.search(clean_body)
	mc = _CC_LAST4_RE.search(clean_body)
	md = _DATE_RE.search(clean_body)
	mr = _REF_RE.search(clean_body)

	source_last4 = ms.group(1) if ms else ""
	dest_last4 = mc.group(1) if mc else ""
	tx_date = (_parse_date(md.group(1), md.group(2), md.group(3)) if md else "") or str(received_on or "")[:10]
	ref_no = mr.group(1).strip().upper() if mr else ""

	narration = f"HDFC BillPay: {biller}"
	if dest_last4:
		narration += f" (XX{dest_last4})"
	if ref_no:
		narration += f" [Ref: {ref_no}]"

	return {
		"tx_date": tx_date,
		"tx_type": "Transfer",
		"amount": amount,
		"reference_no": ref_no,
		"biller_name": biller,
		"source_last4": source_last4,
		"dest_last4": dest_last4,
		"narration": narration[:140],
		"source_kind": "hdfc_billpay",
	}
