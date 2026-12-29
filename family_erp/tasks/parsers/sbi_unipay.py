# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Parser and From/To auto-mapper for SBI UniPay / BBPS bill payment emails.

Supports:
- Single direct/forwarded `donotreply.bbps@alerts.sbi.bank.in` emails
- Bulk forwarded emails containing `.eml` (`message/rfc822`) attachments
- Inline bulk-forwarded text split on `Dear Customer` boundaries
Failure notifications are detected and excluded so failed payments are never imported.
"""

import datetime
import email
import html
import re
from email.header import decode_header

_UNIPAY_SENDER_HINT = "donotreply.bbps@alerts.sbi.bank.in"
_UNIPAY_TEXT_HINT_RE = re.compile(r"\b(sbi\s+unipay|support\.unipay@sbi\.co\.in|donotreply\.bbps@alerts\.sbi\.bank\.in)\b", re.I)
_UNIPAY_FAIL_RE = re.compile(r"\b(failure\s+notification|is\s+failed|transaction\s+failed|payment\s+failed)\b", re.I)
_UNIPAY_SPLIT_RE = re.compile(r"(?=Dear\s+Customer\b)", re.I)

_BILLER_RE = re.compile(
	r"Biller\s+Name\s*:\s*(.+?)(?=\s+(?:Transaction\s+Amount|Transaction\s+Date|Transaction\s+ref|$))",
	re.I,
)
_AMOUNT_RE = re.compile(r"Transaction\s+Amount\s*:\s*(?:₹|Rs\.?|INR)?\s*([\d,]+(?:\.\d{1,2})?)", re.I)
_DATE_RE = re.compile(r"Transaction\s+Date\s*:\s*(\d{1,2})[-/](\d{1,2})[-/](20\d{2})", re.I)
_REF_RE = re.compile(r"Transaction\s+(?:reference|ref\.?)\s*(?:No\.?|Number|#)\s*:\s*([A-Z0-9]{6,32})", re.I)

# Fallback patterns for UniPay failure wording so callers can inspect/log failed refs cleanly
_FAIL_AMT_BILLER_RE = re.compile(
	r"transaction\s+of\s+(?:Rs\.?|INR|₹)?\s*([\d,]+(?:\.\d{1,2})?)\s+for\s+(.+?)\s+under\s+reference\s+no\.?\s*([A-Z0-9]{6,32})",
	re.I,
)

# Built-in defaults; overridden/extended via default JSON `family_unipay_from_map::{company}`
DEFAULT_FROM_OWNER_HINTS = {
	"mdfaisalpapa@gmail.com": "Bank - SBI Faisal",
	"saba.frims@gmail.com": "Bank - SBI Saba",
	"md.ibrahim.bin.faisal@gmail.com": "Bank - SBI Ibbu",
	"faisal": "Bank - SBI Faisal",
	"saba": "Bank - SBI Saba",
	"ibbu": "Bank - SBI Ibbu",
	"ibrahim": "Bank - SBI Ibbu",
}

# Built-in bank keyword -> substring hints matching active CC account names
_BILLER_CARD_KEYWORDS = (
	("au bank", ("au bank",)),
	("kotak", ("kotak",)),
	("axis", ("axis",)),
	("standard chartered", ("standard chart", "standard chartered", "scb")),
	("dbs", ("dbs",)),
	("icici", ("icici",)),
	("hdfc", ("hdfc",)),
	("sbi card", ("sbi cb", "sbi simply")),
	("sbicard", ("sbi cb", "sbi simply")),
)


def _strip_html(text):
	clean = re.sub(r"<style[^>]*>.*?</style>", " ", text or "", flags=re.S | re.I)
	clean = re.sub(r"<script[^>]*>.*?</script>", " ", clean, flags=re.S | re.I)
	clean = re.sub(r"<[^>]+>", " ", clean)
	clean = html.unescape(clean)
	return re.sub(r"\s+", " ", clean).strip()


def _safe_decode(data, charset=None):
	if not isinstance(data, bytes):
		return str(data or "")
	for enc in (charset or "utf-8", "utf-8", "latin-1"):
		try:
			return data.decode(enc, errors="replace")
		except LookupError:
			continue
	return data.decode("utf-8", errors="replace")


def _decode_hdr(val):
	if not val:
		return ""
	out = []
	for data, enc in decode_header(str(val)):
		out.append(_safe_decode(data, enc) if isinstance(data, bytes) else str(data))
	return "".join(out).strip()


def _extract_bare_email(raw):
	m = re.search(r"[\w.+-]+@[\w.-]+\.\w+", str(raw or ""))
	return m.group(0).lower() if m else ""


def _parse_dmy(day_s, mon_s, yr_s):
	try:
		return datetime.date(int(yr_s), int(mon_s), int(day_s)).isoformat()
	except ValueError:
		return ""


def _extract_body_from_email_msg(msg):
	plain_parts = []
	html_parts = []
	if msg.is_multipart():
		for part in msg.walk():
			ct = (part.get_content_type() or "").lower()
			disp = (part.get("Content-Disposition") or "").lower()
			if "attachment" in disp:
				continue
			payload = part.get_payload(decode=True)
			if not payload:
				continue
			txt = _safe_decode(payload, part.get_content_charset())
			if ct == "text/plain":
				plain_parts.append(txt)
			elif ct == "text/html":
				html_parts.append(txt)
	else:
		payload = msg.get_payload(decode=True) or b""
		txt = _safe_decode(payload, msg.get_content_charset())
		if (msg.get_content_type() or "").lower() == "text/html":
			html_parts.append(txt)
		else:
			plain_parts.append(txt)
	return "\n".join(plain_parts) if plain_parts else "\n".join(html_parts)


def is_sbi_unipay_message(subject="", from_address="", body="", attachments=None):
	"""Return True if the email (or its .eml attachments) looks like SBI UniPay / BBPS."""
	subj = str(subject or "")
	frm = str(from_address or "")
	if "unipay" in subj.lower() or _UNIPAY_SENDER_HINT in frm.lower():
		return True
	if _UNIPAY_TEXT_HINT_RE.search(body or ""):
		return True
	for att in (attachments or []):
		fn = str((att or {}).get("filename") or "").lower()
		if "unipay" in fn and fn.endswith(".eml"):
			return True
		if fn.endswith(".eml"):
			raw = (att or {}).get("content") or b""
			if isinstance(raw, str):
				raw = raw.encode("utf-8", errors="replace")
			if _UNIPAY_TEXT_HINT_RE.search(raw[:65536].decode("utf-8", errors="ignore")):
				return True
	return False


def parse_sbi_unipay_email(subject="", body="", to_address="", from_address="", received_on=""):
	"""Parse a single SBI UniPay / BBPS notification email.

	Returns dict `{tx_date, tx_type, amount, reference_no, biller_name, recipient_email, status, narration}`
	or None if the text is not a UniPay transaction notification.
	"""
	subj = str(subject or "").strip()
	clean_body = _strip_html(body or "")
	combined = f"{subj}\n{clean_body}".strip()
	if not _UNIPAY_TEXT_HINT_RE.search(combined) and "unipay" not in subj.lower():
		return None

	m_to_body = re.search(r"To\s*:\s*(?:[^<>\n]*<)?([^\s,;<>]+@[^\s,;<>]+)>?", clean_body, re.I)
	recipient_email = _extract_bare_email(to_address) or (_extract_bare_email(m_to_body.group(1)) if m_to_body else "")

	if _UNIPAY_FAIL_RE.search(subj) or _UNIPAY_FAIL_RE.search(clean_body):
		mf = _FAIL_AMT_BILLER_RE.search(clean_body)
		amt = round(float(mf.group(1).replace(",", "")), 2) if mf else 0.0
		biller = re.sub(r"\s+", " ", mf.group(2)).strip() if mf else ""
		ref = mf.group(3).upper() if mf else ""
		return {
			"tx_date": str(received_on or "")[:10],
			"tx_type": "Transfer",
			"amount": amt,
			"reference_no": ref,
			"biller_name": biller,
			"recipient_email": recipient_email,
			"status": "Failed",
			"narration": f"SBI UniPay FAILED: {biller}".strip(),
			"source_kind": "sbi_unipay",
		}

	mb = _BILLER_RE.search(clean_body)
	ma = _AMOUNT_RE.search(clean_body)
	mr = _REF_RE.search(clean_body)
	if not mb or not ma:
		return None
	try:
		amount = round(float(ma.group(1).replace(",", "")), 2)
	except ValueError:
		return None
	if amount <= 0:
		return None

	biller = re.sub(r"\s+", " ", mb.group(1)).strip(" -_.,:")
	ref_no = mr.group(1).strip().upper() if mr else ""
	md = _DATE_RE.search(clean_body)
	tx_date = _parse_dmy(md.group(1), md.group(2), md.group(3)) if md else str(received_on or "")[:10]
	narration = f"SBI UniPay: {biller}" + (f" [Ref: {ref_no}]" if ref_no else "")

	return {
		"tx_date": tx_date,
		"tx_type": "Transfer",
		"amount": amount,
		"reference_no": ref_no,
		"biller_name": biller,
		"recipient_email": recipient_email,
		"status": "Success",
		"narration": narration[:140],
		"source_kind": "sbi_unipay",
	}


def parse_sbi_unipay_attachments(attachments, outer_subject="", outer_from="", received_on="", body=""):
	"""Parse one or more SBI UniPay notifications from `.eml` attachments and/or email body.

	Returns `(success_items, failed_items)` deduplicated by `(reference_no)` (or date+amount+biller).
	"""
	raw_items = []
	for att in (attachments or []):
		fn = str((att or {}).get("filename") or "")
		if not fn.lower().endswith(".eml"):
			continue
		content = (att or {}).get("content") or b""
		if isinstance(content, str):
			content = content.encode("utf-8", errors="replace")
		try:
			emsg = email.message_from_bytes(content)
		except Exception:
			continue
		inner_subj = _decode_hdr(emsg.get("Subject")) or fn
		inner_from = _decode_hdr(emsg.get("From"))
		inner_to = _decode_hdr(emsg.get("To"))
		inner_dt = str(received_on or "")[:10]
		if emsg.get("Date"):
			try:
				parsed_dt = email.utils.parsedate_to_datetime(emsg.get("Date"))
				inner_dt = parsed_dt.date().isoformat()
			except Exception:
				pass
		inner_body = _extract_body_from_email_msg(emsg)
		parsed = parse_sbi_unipay_email(
			subject=inner_subj,
			body=inner_body,
			to_address=inner_to,
			from_address=inner_from or outer_from,
			received_on=inner_dt,
		)
		if parsed:
			raw_items.append(parsed)

	if not raw_items and body:
		clean_body = _strip_html(body)
		parts = [c.strip() for c in _UNIPAY_SPLIT_RE.split(clean_body) if c.strip()]
		chunks = [c for c in parts if re.match(r"^Dear\s+Customer\b", c, re.I)]
		if len(chunks) >= 2:
			# Extract each message's own header (placed right before its "Dear Customer" block)
			prev_hdr = parts[0] if not re.match(r"^Dear\s+Customer\b", parts[0], re.I) else ""
			for idx_ch, ch in enumerate(chunks):
				next_hdr = ""
				m_next = re.search(r"\bFrom:\s+(?:[^<>\n]{0,80}<)?[^\s<>]+@[^\s<>]+>?", ch, re.I)
				if m_next:
					next_hdr = ch[m_next.start():].strip()
					ch_body = ch[:m_next.start()].strip()
				else:
					ch_body = ch
				m_to = re.search(r"\bTo:\s*(?:[^<>\n]{0,80}<)?([^\s,;<>]+@[^\s,;<>]+)>?", prev_hdr, re.I)
				m_sub = re.search(r"\bSubject:\s*(.+?)(?=\s+Date:|$)", prev_hdr, re.I)
				ch_to = m_to.group(1) if m_to else ""
				ch_subj = m_sub.group(1).strip() if m_sub else outer_subject
				parsed = parse_sbi_unipay_email(
					subject=ch_subj,
					body=ch_body,
					to_address=ch_to,
					from_address=outer_from,
					received_on=received_on,
				)
				if parsed:
					raw_items.append(parsed)
				prev_hdr = next_hdr
		else:
			parsed = parse_sbi_unipay_email(
				subject=outer_subject,
				body=body,
				to_address="",
				from_address=outer_from,
				received_on=received_on,
			)
			if parsed:
				raw_items.append(parsed)

	success_items = []
	failed_items = []
	seen_success = set()
	seen_failed = set()
	for it in raw_items:
		key = it["reference_no"] or (it["tx_date"], it["amount"], it["biller_name"].lower())
		if it["status"] == "Failed":
			if key not in seen_failed:
				seen_failed.add(key)
				failed_items.append(it)
		else:
			if key not in seen_success:
				seen_success.add(key)
				success_items.append(it)
	return success_items, failed_items


def match_unipay_from_account(available_accounts, recipient_email="", outer_subject="", outer_from="", custom_map=None):
	"""Resolve SBI source bank account strictly from available account dicts/names.

	Priority:
	1. Inner `.eml` recipient email (`To:` header)
	2. Keyword in outer/bulk subject (`SBI Faisal`, `SBI Saba`, `SBI Ibbu`)
	3. Outer sender email (`From:` header)
	"""
	acct_names = [a["name"] if isinstance(a, dict) else str(a) for a in (available_accounts or [])]
	if not acct_names:
		return ""
	mapping = dict(DEFAULT_FROM_OWNER_HINTS)
	if isinstance(custom_map, dict):
		for k, v in custom_map.items():
			if k and v:
				mapping[str(k).strip().lower()] = str(v).strip()

	def _find_acct(target):
		tl = str(target or "").strip().lower()
		if not tl:
			return ""
		for nm in acct_names:
			if nm.lower() == tl:
				return nm
		for nm in acct_names:
			if tl in nm.lower():
				return nm
		return ""

	# 1. Exact recipient email match
	rec_email = _extract_bare_email(recipient_email)
	if rec_email and rec_email in mapping:
		hit = _find_acct(mapping[rec_email])
		if hit:
			return hit

	# 2. Subject keyword match (e.g. "SBI Faisal UNIPAY Bulk Transactions")
	subj_low = str(outer_subject or "").lower()
	for key in ("faisal", "saba", "ibbu", "ibrahim"):
		if re.search(rf"\b{key}\b", subj_low) and key in mapping:
			hit = _find_acct(mapping[key])
			if hit:
				return hit

	# 3. Outer sender fallback
	out_email = _extract_bare_email(outer_from)
	if out_email and out_email in mapping:
		hit = _find_acct(mapping[out_email])
		if hit:
			return hit

	return ""


def match_unipay_to_account(biller_name, amount, card_candidates, custom_biller_map=None):
	"""Resolve destination Credit Card account for a UniPay biller name and amount.

	`card_candidates`: list of dicts with `{account, account_name, statement_amount_due, statement_due_remaining}`.
	Returns `(account_name, match_reason)`.
	"""
	bl = str(biller_name or "").strip().lower()
	if not bl or not card_candidates:
		return "", "No biller or candidate cards"

	# 1. Explicit custom biller override map
	custom_matched = []
	if isinstance(custom_biller_map, dict):
		for key, target in custom_biller_map.items():
			if key and str(key).strip().lower() in bl:
				targets = target if isinstance(target, list) else [target]
				matched = [c for c in card_candidates if c["account"] in targets or c.get("account_name") in targets]
				if len(matched) == 1:
					return matched[0]["account"], "Custom biller mapping"
				if len(matched) > 1:
					card_candidates = matched
					custom_matched = matched
					break

	# 2. Match bank keyword to candidate credit card accounts
	kw_hits = []
	for biller_kw, acct_kws in _BILLER_CARD_KEYWORDS:
		if biller_kw in bl:
			for c in card_candidates:
				hay = f"{c.get('account', '')} {c.get('account_name', '')}".lower()
				if any(ak in hay for ak in acct_kws):
					kw_hits.append(c)
			break

	if not kw_hits and custom_matched:
		kw_hits = custom_matched
	if not kw_hits:
		return "", f"No matching card for biller '{biller_name}'"
	if len(kw_hits) == 1:
		return kw_hits[0]["account"], f"Matched biller '{biller_name}'"

	# 3. Multiple cards for same bank: match against statement dues
	amt = float(amount or 0)
	# 3a. Exact match on remaining statement due (within ₹1)
	exact_rem = [
		c for c in kw_hits
		if c.get("statement_due_remaining") is not None
		and float(c["statement_due_remaining"]) >= 1.0
		and abs(float(c["statement_due_remaining"]) - amt) <= 1.0
	]
	if len(exact_rem) == 1:
		return exact_rem[0]["account"], "Exact match to pending statement due"

	# 3b. Exact match on statement Total Amount Due (within ₹1)
	exact_stmt = [
		c for c in kw_hits
		if c.get("statement_amount_due") is not None
		and float(c["statement_amount_due"]) >= 1.0
		and abs(float(c["statement_amount_due"]) - amt) <= 1.0
	]
	if len(exact_stmt) == 1:
		return exact_stmt[0]["account"], "Exact match to statement amount due"

	# 3c. Exactly one card has a positive pending statement due
	with_due = [
		c for c in kw_hits
		if c.get("statement_due_remaining") is not None
		and float(c["statement_due_remaining"]) >= 1.0
	]
	if len(with_due) == 1:
		return with_due[0]["account"], "Only card with pending statement due"

	# 3d. Exactly one card has pending statement due >= payment amount (handles partial/cashback-adjusted payments)
	can_cover = [c for c in with_due if float(c["statement_due_remaining"]) + 1.0 >= amt]
	if len(can_cover) == 1:
		return can_cover[0]["account"], "Matched card with sufficient statement due"

	return "", f"Multiple {biller_name} cards have dues — hold for review"
