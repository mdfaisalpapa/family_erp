# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Pure parser for Groww Demat Transaction & Holding Statement PDFs (`tchs_*.pdf`)
and FY Capital Gains Excel reports (`Capital Gain Report.xlsx`).

Has zero Frappe DB dependencies so it can be unit-tested directly.
"""

from datetime import date, datetime
import io
import re

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 100
MAX_XLSX_BYTES = 20 * 1024 * 1024

_AS_ON_RE = re.compile(r"As\s+on\s+(\d{2}-\d{2}-\d{4})", re.IGNORECASE)
_BO_ID_RE = re.compile(r"BO\s+ID\s*:\s*(\d{8,20})", re.IGNORECASE)
_TRADING_ID_RE = re.compile(r"Trading\s+Id\s*:\s*(\d+)", re.IGNORECASE)
_PAN_RE = re.compile(r"PAN\s+(?:number)?\s*:\s*([A-Z]{5}\d{4}[A-Z])", re.IGNORECASE)
_NAME_RE = re.compile(r"Name\s*:\s*([^\n]+?)(?:\s+Email\s+Id\s*:|\n|$)", re.IGNORECASE)
_HOLDING_ROW_RE = re.compile(
	r"^(IN[EF][A-Z0-9]{7,9})\s+(.+?)\s+"
	r"([\d,]+\.\d+)\s+([\d,]+\.\d+)\s+([\d,]+\.\d+)\s+([\d,]+\.\d+)\s+"
	r"([\d,]+\.\d+)\s+([\d,]+\.\d+)\s+([\d,]+\.\d+)\s+([\d,]+\.\d+)\s+"
	r"([\d,]+\.\d+)\s+([\d,]+\.\d+)$"
)
_TX_ISIN_RE = re.compile(r"^ISIN\s*:\s*(IN[EF][A-Z0-9]{9})\s+ISIN\s+Name\s*:\s*(.+)$", re.IGNORECASE)
_TX_ROW_RE = re.compile(
	r"^(\d{2}-\d{2}-\d{4})\s+(\d+)\s+(CREDIT|DEBIT)\s+(.+?)\s+([\d,]+\.\d+)\s+([\d,]+\.\d+)$",
	re.IGNORECASE,
)


def _dmy_to_iso(raw):
	if isinstance(raw, datetime):
		return raw.date().isoformat()
	if isinstance(raw, date):
		return raw.isoformat()
	s = str(raw or "").strip()
	for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
		try:
			return datetime.strptime(s, fmt).date().isoformat()
		except ValueError:
			continue
	return s


def _num(raw):
	if raw is None:
		return 0.0
	if isinstance(raw, (int, float)):
		return float(raw)
	s = str(raw).strip()
	neg = s.startswith("(") and s.endswith(")")
	if neg:
		s = s[1:-1].strip()
	s = s.replace(",", "").strip()
	try:
		val = float(s) if s else 0.0
		return -val if neg and val != 0 else val
	except ValueError:
		return 0.0


def is_groww_statement_message(subject="", from_address="", attachments=None):
	"""Return True if an email looks like a Groww demat/capital-gains statement."""
	hay = f"{subject or ''} {from_address or ''}".lower()
	if "groww" in hay:
		return True
	for att in (attachments or []):
		fn = str((att or {}).get("filename") or "").lower()
		if fn.startswith("tchs_") or fn.startswith("ros_") or "capital gain report" in fn:
			return True
	return False


def parse_groww_tchs_pdf(raw_bytes, password=""):
	"""Parse a Groww CDSL Transaction & Holding Statement PDF (`tchs_*.pdf`).

	Returns dict:
	  `{bo_id, trading_id, holder_name, pan, as_on_date, total_value, holdings, transactions}`
	"""
	import pdfplumber

	if not raw_bytes or len(raw_bytes) > MAX_PDF_BYTES:
		return None
	pw = password or None
	full_text_parts = []
	with pdfplumber.open(io.BytesIO(raw_bytes), password=pw) as pdf:
		if len(pdf.pages) > MAX_PDF_PAGES:
			return None
		for page in pdf.pages:
			txt = (page.extract_text() or "").strip()
			if txt:
				full_text_parts.append(txt)
	text = "\n".join(full_text_parts)
	if not text or ("HOLDINGS BALANCE" not in text.upper() and "STATEMENT OF TRANSACTION" not in text.upper()):
		return None

	bo_m = _BO_ID_RE.search(text)
	tr_m = _TRADING_ID_RE.search(text)
	pan_m = _PAN_RE.search(text)
	nm_m = _NAME_RE.search(text)
	as_on_m = _AS_ON_RE.search(text)

	holdings = []
	transactions = []
	cur_isin = ""
	cur_isin_name = ""
	in_holdings = False
	total_value = 0.0

	for raw_ln in text.splitlines():
		ln = raw_ln.strip()
		if not ln:
			continue
		up = ln.upper()
		if up.startswith("HOLDINGS BALANCE"):
			in_holdings = True
			continue

		if not in_holdings:
			mi = _TX_ISIN_RE.match(ln)
			if mi:
				cur_isin = mi.group(1).upper()
				cur_isin_name = mi.group(2).strip()
				continue
			mt = _TX_ROW_RE.match(ln)
			if mt and cur_isin:
				transactions.append({
					"date": _dmy_to_iso(mt.group(1)),
					"ref_no": mt.group(2).strip(),
					"direction": mt.group(3).upper(),
					"description": mt.group(4).strip(),
					"isin": cur_isin,
					"name": cur_isin_name,
					"qty": round(_num(mt.group(5)), 4),
					"balance_after": round(_num(mt.group(6)), 4),
				})
		else:
			mh = _HOLDING_ROW_RE.match(ln)
			if mh:
				isin = mh.group(1).upper()
				comp_name = mh.group(2).strip()
				qty = round(_num(mh.group(3)), 4)
				rate = round(_num(mh.group(11)), 4)
				val = round(_num(mh.group(12)), 2)
				asset_class = "Mutual Fund" if isin.startswith("INF") else "Stocks"
				holdings.append({
					"isin": isin,
					"name": comp_name,
					"asset_class": asset_class,
					"units": qty,
					"rate": rate,
					"current_value": val,
				})
			elif holdings and len(holdings[-1]["isin"]) < 12 and re.fullmatch(r"[A-Za-z0-9]{1,2}", ln):
				# pdfplumber occasionally wraps the final 1-2 chars of a 12-char ISIN onto the next line
				holdings[-1]["isin"] = (holdings[-1]["isin"] + ln.upper())[:12]
			elif up == "TOTAL":
				continue
			elif re.fullmatch(r"[\d,]+\.\d{2}", ln) and holdings and total_value == 0.0:
				total_value = round(_num(ln), 2)

	if not total_value and holdings:
		total_value = round(sum(h["current_value"] for h in holdings), 2)

	return {
		"bo_id": bo_m.group(1) if bo_m else "",
		"trading_id": tr_m.group(1) if tr_m else "",
		"holder_name": nm_m.group(1).strip() if nm_m else "",
		"pan": pan_m.group(1).upper() if pan_m else "",
		"as_on_date": _dmy_to_iso(as_on_m.group(1)) if as_on_m else "",
		"total_value": total_value,
		"holdings": holdings,
		"transactions": transactions,
	}


def _decrypt_xlsx_if_needed(raw_bytes, password=""):
	# Unencrypted .xlsx starts with ZIP magic PK\x03\x04
	if raw_bytes[:4] == b"PK\x03\x04" or not password:
		return raw_bytes
	import msoffcrypto  # optional dependency for encrypted Excel files

	out = io.BytesIO()
	office = msoffcrypto.OfficeFile(io.BytesIO(raw_bytes))
	office.load_key(password=password)
	office.decrypt(out)
	return out.getvalue()


def parse_groww_capital_gains_xlsx(raw_bytes, password=""):
	"""Parse a Groww Capital Gain Report Excel workbook (`.xlsx`).

	Returns dict:
	  `{holder_name, pan, fy_label, summary, realized_rows}`
	"""
	import openpyxl

	if not raw_bytes or len(raw_bytes) > MAX_XLSX_BYTES:
		return None
	data = _decrypt_xlsx_if_needed(raw_bytes, password=password)
	wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
	try:
		if "Capital gains" not in wb.sheetnames:
			return None
		ws = wb["Capital gains"]
		holder_name = ""
		pan = ""
		fy_label = ""
		summary = {}
		realized_rows = []
		in_table = False

		for row in ws.iter_rows(values_only=True):
			if not row or not any(v is not None and str(v).strip() != "" for v in row):
				continue
			first = str(row[0] or "").strip()
			c2 = str(row[2] or "").strip() if len(row) > 2 else ""
			c3 = row[3] if len(row) > 3 else None
			c4 = row[4] if len(row) > 4 else None

			if not in_table and c2 == "Name" and c3:
				holder_name = str(c3).strip()
			elif not in_table and c2 == "PAN" and c3:
				pan = str(c3).strip().upper()
			elif not in_table and c2 in ("Equity", "Debt (Specified - Other than Equity)", "Debt (Unspecified - Other than Equity)"):
				summary[c2] = {
					"stcg": round(_num(c3), 2),
					"ltcg": round(_num(c4), 2),
				}
			elif first.upper().startswith("CAPITAL GAINS STATEMENT FOR"):
				fy_label = first.replace("CAPITAL GAINS STATEMENT FOR", "", 1).strip()
			elif first == "Scheme Name":
				in_table = True
				continue
			elif first.startswith("Note:") or first.startswith("Disclaimers:"):
				in_table = False
				continue
			elif in_table and len(row) >= 14 and row[5] and row[9] and first and not first.endswith("Category"):
				realized_rows.append({
					"scheme_name": first,
					"scheme_code": str(row[1] or "").strip(),
					"category": str(row[2] or "").strip(),
					"folio_number": str(row[3] or "").strip(),
					"purchase_tx_id": str(row[4] or "").strip(),
					"purchase_date": _dmy_to_iso(row[5]),
					"units": round(_num(row[6]), 4),
					"purchase_price": round(_num(row[7]), 4),
					"redeem_tx_id": str(row[8] or "").strip(),
					"redeem_date": _dmy_to_iso(row[9]),
					"grandfathered_nav": round(_num(row[10]), 4),
					"redeem_price": round(_num(row[11]), 4),
					"stcg": round(_num(row[12]), 2),
					"ltcg": round(_num(row[13]), 2),
				})
		return {
			"holder_name": holder_name,
			"pan": pan,
			"fy_label": fy_label,
			"summary": summary,
			"realized_rows": realized_rows,
		}
	finally:
		wb.close()
