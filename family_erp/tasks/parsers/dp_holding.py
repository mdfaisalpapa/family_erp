# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Pure parser for CDSL DP Holding Statement PDFs (e.g. IndusInd Securities / Reliance Money `DPHolding_*.pdf`).

Has zero Frappe DB dependencies so it can be unit-tested directly.
"""

from datetime import datetime
import io
import re

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 100

_BO_ID_RE = re.compile(r"Bo\s+ID\s*([0-9 ]{8,24})", re.IGNORECASE)
_NAME_RE = re.compile(r"^\s*Name\s+(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
_AS_ON_RE = re.compile(r"Holding\s+Statement\s+As\s+on\s+Date\s+(\d{1,2}-[A-Za-z]{3}-\d{4})", re.IGNORECASE)
_TOTAL_RE = re.compile(
	r"Total\s+Value\s+of\s+Holding\b[^\n]*?(?:Rs\.?|₹)\s*:?\s*([\d,]+(?:\.\d{1,2})?)",
	re.IGNORECASE,
)
_SCRIP_ISIN_RE = re.compile(r"^(.+?)\s+(IN[EF][A-Z0-9]{9})$")
_VALUE_RE = re.compile(r"Value\s*\(\s*Rs\.?\s*\)\s*:\s*([\d,]+(?:\.\d{1,2})?)", re.IGNORECASE)
_QTY_LINE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s+\d+(?:\.\d+)?(?:\s+\d+(?:\.\d+)?)*$")


def _parse_d_mon_y(raw):
	s = str(raw or "").strip()
	for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%d/%m/%Y", "%Y-%m-%d"):
		try:
			return datetime.strptime(s, fmt).date().isoformat()
		except ValueError:
			continue
	return ""


def _num(raw):
	try:
		return float(str(raw or "0").replace(",", "").strip())
	except ValueError:
		return 0.0


def parse_dp_holding_text(text):
	"""Parse extracted text from a CDSL `DPHolding_*.pdf` statement."""
	if not text or "HOLDING STATEMENT" not in text.upper():
		return None

	bo_m = _BO_ID_RE.search(text)
	bo_id = re.sub(r"\s+", "", bo_m.group(1)) if bo_m else ""
	nm_m = _NAME_RE.search(text)
	holder_name = nm_m.group(1).strip() if nm_m else ""
	as_on_m = _AS_ON_RE.search(text)
	as_on_date = _parse_d_mon_y(as_on_m.group(1)) if as_on_m else ""
	tot_m = _TOTAL_RE.search(text)
	total_value = round(_num(tot_m.group(1)), 2) if tot_m else 0.0

	holdings = []
	cur = None
	for raw_ln in text.splitlines():
		ln = raw_ln.strip()
		if not ln:
			continue
		ms = _SCRIP_ISIN_RE.match(ln)
		if ms:
			name = re.sub(r"\s+", " ", ms.group(1)).strip()
			isin = ms.group(2).upper()
			cur = {
				"isin": isin,
				"name": name[:80],
				"asset_class": "Mutual Fund" if isin.startswith("INF") else "Stocks",
				"units": 0.0,
				"rate": 0.0,
				"current_value": 0.0,
			}
			continue
		if cur is not None:
			mq = _QTY_LINE_RE.match(ln)
			if mq and cur["units"] == 0.0:
				cur["units"] = round(_num(mq.group(1)), 4)
				continue
			mv = _VALUE_RE.search(ln)
			if mv:
				cur["current_value"] = round(_num(mv.group(1)), 2)
				if cur["units"] > 0 and cur["current_value"] > 0:
					cur["rate"] = round(cur["current_value"] / cur["units"], 4)
				if cur["units"] > 0 or cur["current_value"] > 0:
					holdings.append(cur)
				cur = None

	if not total_value and holdings:
		total_value = round(sum(h["current_value"] for h in holdings), 2)

	if not holdings and not bo_id:
		return None

	return {
		"bo_id": bo_id,
		"holder_name": holder_name,
		"as_on_date": as_on_date,
		"total_value": total_value,
		"holdings": holdings,
	}


def parse_dp_holding_pdf(raw_bytes, password=None):
	"""Open and parse a CDSL `DPHolding_*.pdf` byte payload."""
	import pdfplumber

	if not raw_bytes or len(raw_bytes) > MAX_PDF_BYTES:
		return None
	with pdfplumber.open(io.BytesIO(raw_bytes), password=(password or None)) as pdf:
		if len(pdf.pages) > MAX_PDF_PAGES:
			return None
		text = "\n".join((p.extract_text() or "") for p in pdf.pages)
	return parse_dp_holding_text(text)
