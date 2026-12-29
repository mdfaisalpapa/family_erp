# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Parser for CAMS + KFintech Consolidated Account Statement (CAS) PDFs.

Handles both Demat and Non-Demat mutual fund schemes, including wrapped 12-char ISINs
(e.g. ``ISIN: INF179K01`` followed by ``YM7(...)`` on the next line).
"""

import io
import re
from datetime import datetime

_PERIOD_RE = re.compile(
	r"(\d{2}-[A-Za-z]{3}-\d{4})\s+To\s+(\d{2}-[A-Za-z]{3}-\d{4})",
	re.IGNORECASE,
)
_FOLIO_RE = re.compile(
	r"^Folio\s+No:\s*([0-9A-Za-z/\s-]+?)(?:\s+PAN:\s*([A-Z0-9]{10}))?(?:\s+KYC:|\s+PAN:|$)",
	re.IGNORECASE,
)
_SCHEME_LINE_RE = re.compile(r"^([A-Z0-9]+)-(.+?)\s*-\s*ISIN:\s*([A-Z0-9]+)(.*)$")
MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 100

_CLOSING_RE = re.compile(
	r"Closing\s+Unit\s+Balance:\s*([\d,]+(?:\.\d+)?)\s+"
	r"NAV\s+on\s+(\d{2}-[A-Za-z]{3}-\d{4}):\s*(?:INR\s*)?([\d,]+(?:\.\d+)?)\s+"
	r"Total\s+Cost\s+Value:\s*(?:INR\s*)?([\d,]+(?:\.\d+)?)\s+"
	r"Market\s+Value\s+on\s+\d{2}-[A-Za-z]{3}-\d{4}:\s*(?:INR\s*)?([\d,]+(?:\.\d+)?)",
	re.IGNORECASE,
)
_ISIN_RE = re.compile(r"^INF[A-Z0-9]{9}$")


def _to_float(raw):
	return float(str(raw or "0").replace(",", "").strip())


def _to_iso(raw):
	s = (raw or "").strip()
	for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%d/%m/%Y"):
		try:
			return datetime.strptime(s, fmt).date().isoformat()
		except ValueError:
			continue
	return s


def _normalize_scheme_name(raw_name):
	name = re.sub(r"\s+", " ", (raw_name or "").strip())
	# Strip trailing (Non-Demat) / (Demat) / (Non Demat) markers
	name = re.sub(r"\s*\((?:Non[\s-]?)?Demat\)\s*$", "", name, flags=re.IGNORECASE).strip()
	# Clean trailing hyphen before parenthetical noise
	name = re.sub(r"\s*-\s*$", "", name).strip()
	return name


def parse_cams_cas_text(pages_text):
	"""Parse extracted text pages of a CAMS/KFintech CAS PDF.

	Returns a dict:
	``{period_from, period_to, schemes: [...]}`` where each scheme has:
	``folio, pan, rta_code, name, isin, mode, registrar, advisor, units, nav_date, nav, cost_basis, market_value``.
	"""
	if not pages_text:
		return {"period_from": "", "period_to": "", "schemes": []}

	full_text = "\n".join(p or "" for p in pages_text)
	period_from = period_to = ""
	m_per = _PERIOD_RE.search(full_text)
	if m_per:
		period_from = _to_iso(m_per.group(1))
		period_to = _to_iso(m_per.group(2))

	lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
	schemes = []
	current_folio = ""
	current_pan = ""
	current_scheme = None

	i = 0
	while i < len(lines):
		ln = lines[i]

		m_folio = _FOLIO_RE.match(ln)
		if m_folio:
			current_folio = re.sub(r"\s+", " ", m_folio.group(1)).strip()
			current_pan = m_folio.group(2).strip().upper() if m_folio.group(2) else ""
			current_scheme = None
			i += 1
			continue

		m_sch = _SCHEME_LINE_RE.match(ln)
		if m_sch:
			rta_code = m_sch.group(1).strip()
			raw_name = m_sch.group(2).strip()
			isin_part = m_sch.group(3).strip().upper()
			tail = m_sch.group(4) or ""

			# Handle wrapped 12-char ISIN across line break (e.g. INF179K01 + YM7(Advisor: ...))
			combined_tail = tail
			if len(isin_part) < 12 and i + 1 < len(lines):
				nxt = lines[i + 1]
				need = 12 - len(isin_part)
				m_wrap = re.match(rf"^([A-Z0-9]{{1,{need}}})(.*)$", nxt)
				if m_wrap:
					cand = isin_part + m_wrap.group(1).upper()
					if _ISIN_RE.match(cand):
						isin_part = cand
						combined_tail = (tail + " " + (m_wrap.group(2) or "")).strip()
						i += 1

			# Also check next line for Registrar: KFINTECH / CAMS
			reg_blob = combined_tail
			if "REGISTRAR" in reg_blob.upper() and i + 1 < len(lines) and re.match(r"^(?:CAMS|KFINTECH)\b", lines[i + 1], re.I):
				reg_blob += " " + lines[i + 1]
				i += 1

			mode = "Non-Demat" if re.search(r"\bNon[\s-]?Demat\b", raw_name + " " + combined_tail, re.I) else (
				"Demat" if re.search(r"\bDemat\b", raw_name + " " + combined_tail, re.I) else ""
			)
			m_reg = re.search(r"Registrar\s*:\s*(CAMS|KFINTECH)", reg_blob, re.I)
			registrar = m_reg.group(1).upper() if m_reg else ""
			m_adv = re.search(r"Advisor\s*:\s*(?!Registrar\b)([A-Z0-9-]+)", reg_blob, re.I)
			advisor = m_adv.group(1).upper() if m_adv else ""

			current_scheme = {
				"folio": current_folio,
				"pan": current_pan,
				"rta_code": rta_code,
				"name": _normalize_scheme_name(raw_name),
				"isin": isin_part if _ISIN_RE.match(isin_part) else "",
				"mode": mode,
				"registrar": registrar,
				"advisor": advisor,
				"units": 0.0,
				"nav_date": "",
				"nav": 0.0,
				"cost_basis": 0.0,
				"market_value": 0.0,
			}
			i += 1
			continue

		if current_scheme is not None:
			m_cls = _CLOSING_RE.search(ln)
			if not m_cls and "closing unit balance" in ln.lower() and i + 1 < len(lines):
				joined_cls = ln + " " + lines[i + 1]
				m_cls = _CLOSING_RE.search(joined_cls)
				if not m_cls and i + 2 < len(lines):
					m_cls = _CLOSING_RE.search(joined_cls + " " + lines[i + 2])
			if m_cls:
				current_scheme["units"] = round(_to_float(m_cls.group(1)), 4)
				current_scheme["nav_date"] = _to_iso(m_cls.group(2))
				current_scheme["nav"] = round(_to_float(m_cls.group(3)), 4)
				current_scheme["cost_basis"] = round(_to_float(m_cls.group(4)), 2)
				current_scheme["market_value"] = round(_to_float(m_cls.group(5)), 2)
				if current_scheme["units"] > 0:
					schemes.append(current_scheme)
				current_scheme = None

		i += 1

	if not schemes:
		return None
	return {"period_from": period_from, "period_to": period_to, "schemes": schemes}


def parse_cams_cas_pdf(raw_bytes, password=None):
	"""Decrypt (in-memory only) and parse a CAMS/KFintech CAS PDF."""
	if not raw_bytes:
		return {"period_from": "", "period_to": "", "schemes": []}
	if len(raw_bytes) > MAX_PDF_BYTES:
		raise ValueError(f"CAS PDF exceeds maximum allowed size ({MAX_PDF_BYTES} bytes).")
	import pdfplumber

	with pdfplumber.open(io.BytesIO(raw_bytes), password=(password or None)) as pdf:
		if len(pdf.pages) > MAX_PDF_PAGES:
			raise ValueError(f"CAS PDF exceeds maximum allowed pages ({MAX_PDF_PAGES}).")
		pages_text = [(p.extract_text() or "") for p in pdf.pages]
	return parse_cams_cas_text(pages_text)
