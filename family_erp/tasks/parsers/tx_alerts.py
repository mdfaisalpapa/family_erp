# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Parser for instant Indian bank, credit card, and UPI transaction alert emails.

Extracts: tx_date, tx_type ('Expense'|'Income'), amount, reference_no (UTR/RRN/Ref#),
account_suffix (last 4 digits), merchant, and narration.
"""

import datetime
import html
import re

from frappe.utils import flt

_ALERT_HINT_RE = re.compile(
	r"\b(debited|credited|spent|transaction\s+alert|upi\s+txn|payment\s+of|withdrawn|deposited|pos\s+txn|card\s+ending|a/c\s+ending|ending\s+\d{4}|inr\s*[\d,]+|rs\.?\s*[\d,]+|₹\s*[\d,]+)\b",
	re.I,
)
_IGNORE_BODY_RE = re.compile(
	r"\b(is\s+the\s+otp\s+for\s+the\s+transaction|one[\s-]?time\s+password)\b",
	re.I,
)
_BALANCE_ONLY_RE = re.compile(r"\bavailable\s+balance\s+in\s+your\s+account\s+ending\b", re.I)
_TX_VERB_RE = re.compile(
	r"\b(debited|credited|spent|withdrawn|deposited|charged|paid\s+to|sent\s+(?:rs|inr|₹)|refund(?:ed)?|purchase)\b",
	re.I,
)
_ALERT_SPLIT_RE = re.compile(r"(?=Dear\s+Customer\b)", re.I)

_AMT_RE = re.compile(r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d{1,2})?)", re.I)
_REF_RE = re.compile(
	r"(?:UPI\s*(?:transaction\s*)?(?:Ref(?:erence)?\s*(?:Number|No\.?|ID|#)?|UTR)|UTR\s*(?:Number|No\.?|#)?|RRN|UMRN|Ref(?:erence)?\s*(?:Number|No\.?|ID|#)?|Txn\s*(?:ID|No\.?|#)|IMPS\s*Ref(?:\s*No\.?)?)\s*(?:is\b|[:#\-])?\s*((?=[A-Z0-9]*\d)[A-Z0-9]{6,32})",
	re.I,
)
_SUFFIX_RE = re.compile(
	r"(?:ending\s*(?:with|in)?|a/c|account|card|xx|\*{2,})\s*[:\-]?\s*(?:x|\*)*(\d{4})\b",
	re.I,
)
_SPENT_AT_RE = re.compile(
	r"\bspent\b.{0,40}?\bat\s+([A-Za-z0-9@._&*\- ]{2,48}?)(?=\s+(?:on|dated|ref|upi|utr|rrn|avl|avail|bal|if\s+not|not\s+you)\b|\s*[.,]|$)",
	re.I,
)
_CARD_REVERSAL_AT_RE = re.compile(
	r"\b(?:card|a/c|account)\s+ending\s+(?:x|\*)*\d{4}\s+at\s+([A-Za-z0-9@._&*\- ]{2,48}?)(?=\s+(?:on|dated|ref|upi|utr|rrn|avl|avail|bal|if\s+not|not\s+you)\b|\s*[.,]|$)",
	re.I,
)
_REVERSED_TX_RE = re.compile(r"\bis\s+reversed\b|\bhas\s+been\s+reversed\b|\breversal\s+of\b", re.I)
_MERCHANT_RE = re.compile(
	r"\b(?:at|to|towards|for|via|from|info\s*[:\-]?|VPA)\s+([A-Za-z0-9@._&*\- ]{3,48}?)(?=\s+(?:on|dated|ref|upi|utr|rrn|avl|avail|bal|if\s+not|not\s+you)\b|\s*[.,]|$)",
	re.I,
)
_DATE_DMY_RE = re.compile(r"\b(\d{1,2})[-/](\d{1,2})[-/](20\d{2}|\d{2})\b")
_DATE_ISO_RE = re.compile(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b")
_DATE_TEXT_RE = re.compile(
	r"\b(\d{1,2})[\s\-]*(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[\s,\-]*(20\d{2}|\d{2})\b",
	re.I,
)
_DATE_MDY_TEXT_RE = re.compile(
	r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[\s\-]+(\d{1,2})[,\s\-]+(20\d{2}|\d{2})\b",
	re.I,
)
_TIME_RE = re.compile(
	r"\b(?:at\s+|@\s*)?(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM|hrs?)?\b",
	re.I,
)
_NON_TX_DATE_RE = re.compile(
	r"\b(?:customer|member|account\s+open(?:ed)?|valid\s+(?:till|thru|upto|from)|expires?(?:\s+on)?|dob|date\s+of\s+birth|since)\s*(?:on|since|:)?\s*(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|\d{1,2}[\s\-]*[A-Za-z]{3,9}[\s,\-]*\d{2,4}|[A-Za-z]{3,9}[\s\-]+\d{1,2}[,\s\-]+\d{2,4})",
	re.I,
)
_MONTHS = {
	"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
	"jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_BALANCE_RE = re.compile(
	r"Available\s+balance\s+in\s+your\s+account\s+ending\s+(?:XX|\*)*(\d{4})\s+is\s+(?:Rs\.?|INR|₹|\s)+([\d,]+(?:\.\d{1,2})?)\s+as\s+on\s+(\d{1,2}[-/ ]\w+[-/ ]\d{2,4})",
	re.I,
)
_DEPOSIT_REF_RE = re.compile(
	r"Reference\s+Details\s*:\s*(.+?)(?=\s+Available\s+Balance|\s+For\s+real-time|$)",
	re.I,
)
_UPI_TOWARDS_VPA_RE = re.compile(
	r"towards\s+VPA\s+([^\s]+(?:\s*\([^)]+\))?)(?=\s+on\s+|\s*\.|$)",
	re.I,
)
_UPI_PAID_TO_RE = re.compile(
	r"Paid\s+to\s+([^\s]+)(?=\s+Date\s*:|\s+on\s+|\s+UPI\s+|\s*\.|$)",
	re.I,
)
_UPI_SENDER_RE = re.compile(
	r"Sender\s*:\s*(.+?)(?=\s+[a-z]\.\s+UPI|\s+UPI\s+Ref|\s+Need\s+Help|$)",
	re.I,
)
_NACH_TOWARDS_RE = re.compile(
	r"towards\s+([A-Za-z0-9,./\- ]+?)(?=\s+with\s+UMRN|\s+on\s+|$)",
	re.I,
)
_HDFC_ADDED_TO_RE = re.compile(
	r"\badded\s+to\s+([A-Za-z0-9@._&*\- ]{3,64}?)(?=\s+account\s+on|\s+on\s+|$)",
	re.I,
)
_SBI_DC_OWNER_RE = re.compile(r"Terminal\s+Owner\s+Name\s+(.+?)\s+Terminal\s+Id\b", re.I)
_SBI_DC_DT_RE = re.compile(r"Date\s*&\s*Time\s+([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4},?\s+\d{1,2}:\d{2}(?::\d{2})?)", re.I)
_SBI_DC_TXN_RE = re.compile(r"Transaction\s+Number\s+([A-Z0-9]{6,32})", re.I)
_SBI_DC_AMT_RE = re.compile(r"Amount\s*\((?:INR|Rs\.?)\)\s*([\d,]+(?:\.\d{1,2})?)", re.I)
_SBI_DC_LAST4_RE = re.compile(r"Last\s+4\s+Digit\s+of\s+Card\s*[X*]*(\d{4})\b", re.I)
_SBI_DC_TYPE_RE = re.compile(r"Transaction\s+Type\s+([A-Za-z_ ]+?)(?=\s+Channel\b|\s+City\b|$)", re.I)
_NEXT_MSG_HDR_RE = re.compile(r"\bFrom:\s+(?:HDFC|alerts|\"|[^<\n]{0,80}<[^>\s@]{1,64}@[^>\s]{1,80}>)", re.I)


def _parse_sbi_debit_card_alert(clean_body, received_on=""):
	"""Parse SBI Debit Card HTML-table transaction alert email."""
	if not re.search(r"Valued\s+SBI\s+Debit\s+Card\s+Holder", clean_body or "", re.I):
		return None
	amt_m = _SBI_DC_AMT_RE.search(clean_body)
	if not amt_m:
		return None
	amount = round(flt(amt_m.group(1).replace(",", "")), 2)
	if amount <= 0:
		return None
	owner_m = _SBI_DC_OWNER_RE.search(clean_body)
	merchant = re.sub(r"\s+", " ", owner_m.group(1)).strip(" -_.,:")[:80] if owner_m else "SBI Debit Card"
	dt_m = _SBI_DC_DT_RE.search(clean_body)
	dt_text = dt_m.group(1) if dt_m else clean_body
	tx_date = _parse_alert_date(dt_text, fallback=received_on)
	tx_time = _parse_alert_time(dt_text)
	ref_m = _SBI_DC_TXN_RE.search(clean_body)
	ref_no = ref_m.group(1).strip().upper() if ref_m else ""
	suf_m = _SBI_DC_LAST4_RE.search(clean_body)
	acct_suffix = suf_m.group(1) if suf_m else ""
	type_m = _SBI_DC_TYPE_RE.search(clean_body)
	tx_kind = (type_m.group(1).strip().upper() if type_m else "")
	tx_type = "Income" if any(k in tx_kind for k in ("CREDIT", "REFUND", "REVERSAL", "DEPOSIT")) else "Expense"
	narration = merchant
	if acct_suffix and f"XX{acct_suffix}" not in narration.upper():
		narration = f"{narration} (XX{acct_suffix})"
	return {
		"tx_date": tx_date,
		"tx_time": tx_time,
		"tx_type": tx_type,
		"amount": amount,
		"reference_no": ref_no,
		"account_suffix": acct_suffix,
		"merchant": merchant,
		"narration": narration[:140],
		"source_kind": "alert",
	}


def _strip_html(text):
	clean = re.sub(r"<style[^>]*>.*?</style>", " ", text or "", flags=re.S | re.I)
	clean = re.sub(r"<script[^>]*>.*?</script>", " ", clean, flags=re.S | re.I)
	clean = re.sub(r"<[^>]+>", " ", clean)
	clean = html.unescape(clean)
	return re.sub(r"\s+", " ", clean).strip()


def _extract_first_date(text):
	for m_iso in _DATE_ISO_RE.finditer(text or ""):
		try:
			return datetime.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))).isoformat()
		except ValueError:
			continue
	for m_txt in _DATE_TEXT_RE.finditer(text or ""):
		yr = int(m_txt.group(3))
		if yr < 100:
			yr += 2000
		mon = _MONTHS[m_txt.group(2)[:3].lower()]
		try:
			return datetime.date(yr, mon, int(m_txt.group(1))).isoformat()
		except ValueError:
			continue
	for m_mdy in _DATE_MDY_TEXT_RE.finditer(text or ""):
		yr = int(m_mdy.group(3))
		if yr < 100:
			yr += 2000
		mon = _MONTHS[m_mdy.group(1)[:3].lower()]
		try:
			return datetime.date(yr, mon, int(m_mdy.group(2))).isoformat()
		except ValueError:
			continue
	for m_dmy in _DATE_DMY_RE.finditer(text or ""):
		yr = int(m_dmy.group(3))
		if yr < 100:
			yr += 2000
		try:
			return datetime.date(yr, int(m_dmy.group(2)), int(m_dmy.group(1))).isoformat()
		except ValueError:
			continue
	return ""


def _parse_alert_date(text, fallback=""):
	cleaned = _NON_TX_DATE_RE.sub(" ", text or "")
	for m_ctx in re.finditer(
		r"\b(?:on|dated|date\s*:|as\s+on)\s+([^\n.,;]{6,28})",
		cleaned,
		re.I,
	):
		hit = _extract_first_date(m_ctx.group(1))
		if hit:
			return hit
	hit = _extract_first_date(cleaned)
	if hit:
		return hit
	return str(fallback or "")[:10]


def _parse_alert_time(text):
	"""Extract 24-hour HH:MM:SS transaction timestamp from alert text if present."""
	if not text:
		return ""
	# Prefer explicit "at HH:MM[:SS] [AM/PM]" or "HH:MM:SS" over bare numbers
	candidates = list(_TIME_RE.finditer(text))
	for m in sorted(candidates, key=lambda x: (0 if x.group(3) else 1, 0 if x.group(0).lower().startswith(("at", "@")) else 1)):
		hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
		ampm = (m.group(4) or "").upper()
		if ampm == "PM" and hh < 12:
			hh += 12
		elif ampm == "AM" and hh == 12:
			hh = 0
		if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
			return f"{hh:02d}:{mm:02d}:{ss:02d}"
	return ""


def parse_balance_alert_email(subject="", body="", received_on=""):
	"""Extract balance snapshot from HDFC 'View: Account update' alert emails."""
	clean_body = _strip_html(body or "")
	m = _BALANCE_RE.search(clean_body)
	if not m:
		return None
	return {
		"account_suffix": m.group(1),
		"balance": round(flt(m.group(2).replace(",", "")), 2),
		"as_on": _parse_alert_date(m.group(3), fallback=received_on),
		"source_kind": "balance_alert",
	}


def parse_balance_alert_emails(subject="", body="", received_on=""):
	"""Parse one or more balance alert snapshots from a single or bulk-forwarded (<hr>-split) email."""
	raw_body = body or ""
	hr_chunks = [c.strip() for c in re.split(r"<hr\b[^>]*>", raw_body, flags=re.I) if c and c.strip()]
	if len(hr_chunks) < 2:
		# Fallback to splitting on "Dear Customer" boundaries for plain-text forwarded digests
		clean_body = _strip_html(raw_body)
		dc_chunks = [c.strip() for c in _ALERT_SPLIT_RE.split(clean_body) if re.match(r"^Dear\s+Customer\b", c.strip(), re.I)]
		chunks = dc_chunks if len(dc_chunks) >= 2 else [raw_body]
	else:
		chunks = hr_chunks

	out = []
	seen = set()
	for ch in chunks:
		parsed = parse_balance_alert_email(subject=subject if len(chunks) == 1 else "", body=ch, received_on=received_on)
		if not parsed:
			continue
		key = (parsed.get("account_suffix"), parsed.get("balance"), parsed.get("as_on"))
		if key in seen:
			continue
		seen.add(key)
		out.append(parsed)
	return out


_IGNORE_RE = re.compile(
	r"\b(otp|one[\s-]?time\s+password|verification\s+code|statement\s+(?:is\s+)?(?:ready|generated|attached)|e-?statement|login\s+alert|security\s+alert)\b",
	re.I,
)


def parse_tx_alert_email(subject="", body="", from_address="", received_on=""):
	"""Return structured alert dict if email looks like a single-tx bank/card/UPI alert, else None."""
	subj = str(subject or "").strip()
	clean_body = _strip_html(body or "")
	combined = f"{subj}\n{clean_body}".strip()
	if not combined:
		return None
	if _IGNORE_RE.search(subj) or _IGNORE_BODY_RE.search(clean_body):
		return None
	sbi_dc = _parse_sbi_debit_card_alert(clean_body, received_on=received_on)
	if sbi_dc:
		return sbi_dc
	if _BALANCE_ONLY_RE.search(clean_body) and not _TX_VERB_RE.search(clean_body):
		return None
	if not _ALERT_HINT_RE.search(combined):
		return None

	# Determine direction — prefer strong transaction-verb phrases over generic footer/body words
	is_card_bill_from_acct = bool(
		re.search(
			r"\breceived\s+from\s+(?:your\s+)?(?:a/c|account)\b.{0,60}\btowards\s+(?:your\s+)?(?:credit\s+)?card\b",
			combined,
			re.I,
		)
	)
	strong_cr = re.search(
		r"\b(credited\s+(?:to|into|back|in)|has\s+been\s+credited|was\s+credited|is\s+credited|refund\s+of\s+(?:₹|rs\.?|inr|\d)|refunded\s+(?:to|into|back)|cashback\s+(?:credited|of)|received\s+(?:from(?!\s+(?:your\s+)?(?:a/c|account)\b.{0,60}\btowards\s+(?:your\s+)?(?:credit\s+)?card\b)|in|into)|deposited\s+(?:in|to|into))\b",
		combined,
		re.I,
	)
	strong_dr = re.search(
		r"\b(debited\s+(?:from|with|by)|has\s+been\s+debited|was\s+debited|is\s+debited|deducted\s+from|spent\s+(?:on|at)|withdrawn\s+from|sent\s+(?:rs|inr|₹)|charged\s+(?:on|to|for)|paid\s+to)\b",
		combined,
		re.I,
	)
	if is_card_bill_from_acct and not re.search(r"\bcredited\s+(?:to|into)\s+(?:your\s+)?(?:credit\s+)?card\b", combined, re.I):
		tx_type = "Expense"
	elif strong_cr and not strong_dr:
		tx_type = "Income"
	elif strong_dr and not strong_cr:
		tx_type = "Expense"
	elif strong_cr and strong_dr:
		tx_type = "Income" if strong_cr.start() < strong_dr.start() else "Expense"
	else:
		is_credit = bool(re.search(r"\b(credited|received|deposited|refund(?:ed)?|cashback\s+credited)\b", combined, re.I)) and not is_card_bill_from_acct
		is_debit = bool(re.search(r"\b(debited|deducted|spent|charged|withdrawn|paid|purchase|sent\s+(?:rs|inr|₹))\b", combined, re.I))
		if not is_credit and not is_debit:
			return None
		tx_type = "Income" if (is_credit and not is_debit) else "Expense"

	# Extract amount (skip "Avl Bal / Available limit" figures)
	scrubbed = re.sub(
		r"(?:avl\.?|avail(?:able)?|closing|total|current|credit)?\s*(?:bal(?:ance)?|limit)\b(?:\s+(?:on|for|in|of)\s+(?:your\s+)?(?:a/c|account|card)(?:\s+ending(?:\s+(?:with|in))?)?(?:\s*(?:x|\*)*\d{2,6})?)?\s*(?:is|:|-)?\s*(?:₹|Rs\.?|INR)?\s*[\d,]+(?:\.\d{1,2})?",
		" ",
		combined,
		flags=re.I,
	)
	amts = [round(flt(x.replace(",", "")), 2) for x in _AMT_RE.findall(scrubbed)]
	amts = [a for a in amts if a > 0]
	if not amts:
		return None
	amount = amts[0]

	ref_m = _REF_RE.search(combined)
	ref_no = ref_m.group(1).strip().upper() if ref_m else ""

	suf_m = _SUFFIX_RE.search(combined)
	acct_suffix = suf_m.group(1) if suf_m else ""

	merchant = ""
	for pat in (
		(_DEPOSIT_REF_RE if tx_type == "Income" else None),
		_UPI_SENDER_RE if tx_type == "Income" else None,
		_UPI_TOWARDS_VPA_RE,
		_UPI_PAID_TO_RE,
		(_HDFC_ADDED_TO_RE if tx_type == "Expense" else None),
		_CARD_REVERSAL_AT_RE,
		_SPENT_AT_RE,
		_NACH_TOWARDS_RE,
		_MERCHANT_RE,
	):
		if not pat:
			continue
		m = pat.search(clean_body or subj)
		if m:
			raw_cand = re.sub(r"\s+", " ", m.group(1)).strip(" -_.,:")
			vpa_m = re.search(r"(\(VPA:[^)]*\))", raw_cand, re.I)
			if vpa_m and len(raw_cand) > 80:
				suffix = vpa_m.group(1)
				prefix = raw_cand[: vpa_m.start()].strip()
				keep_len = max(10, 79 - len(suffix))
				cand = f"{prefix[:keep_len].strip()} {suffix}"
			else:
				cand = raw_cand[:80]
			if cand.lower() not in ("your", "the", "inr", "rs", "upi", "more details", "check your", "view recent", "modify or"):
				merchant = cand
				break

	tx_date = _parse_alert_date(combined, fallback=received_on)
	tx_time = _parse_alert_time(clean_body or subj)
	if merchant and _REVERSED_TX_RE.search(combined) and "reversal" not in merchant.lower():
		narration = f"Reversal at {merchant}"
	else:
		narration = merchant or subj[:80] or f"Bank Alert {tx_type}"
	if acct_suffix and f"XX{acct_suffix}" not in narration.upper():
		narration = f"{narration} (XX{acct_suffix})"

	return {
		"tx_date": tx_date,
		"tx_time": tx_time,
		"tx_type": tx_type,
		"amount": amount,
		"reference_no": ref_no,
		"account_suffix": acct_suffix,
		"merchant": merchant,
		"narration": narration[:140],
		"source_kind": "alert",
	}


def parse_tx_alert_emails(subject="", body="", from_address="", received_on=""):
	"""Parse one or more bank/card/UPI alerts from a single or bulk-forwarded email."""
	clean_body = _strip_html(body or "")
	chunks = [c.strip() for c in _ALERT_SPLIT_RE.split(clean_body) if re.match(r"^Dear\s+Customer\b", c.strip(), re.I)]
	if len(chunks) >= 2:
		out = []
		seen = set()
		for ch in chunks:
			# Strip the next forwarded email's header block (From: ... To: ... Subject: ... Date: ...)
			hdr_m = _NEXT_MSG_HDR_RE.search(ch)
			if hdr_m:
				ch = ch[: hdr_m.start()].strip()
			parsed = parse_tx_alert_email(subject="", body=ch, from_address=from_address, received_on=received_on)
			if not parsed:
				continue
			key = (parsed.get("tx_date"), parsed.get("tx_type"), parsed.get("amount"), parsed.get("account_suffix"), parsed.get("reference_no"))
			if parsed.get("reference_no") and key in seen:
				continue
			seen.add(key)
			out.append(parsed)
		return out
	single = parse_tx_alert_email(subject=subject, body=body, from_address=from_address, received_on=received_on)
	return [single] if single else []
