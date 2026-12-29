# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Tier-3 bundle APIs: YoY & Category Variance (I&E + TNEB), Smart Receipt OCR Auto-Fill, 90-Day Rule Replay Simulator, and Monthly Household Snapshot preview/send."""

import base64
import io
import re

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, today

from family_erp.api.portal_common import resolve_portal_company as _resolve_portal_company
from family_erp.api.strategic import _parse_fy
from family_erp.setup.permissions import has_cross_company_property_access


# ---------- 1. Year-over-Year (YoY) Category & TNEB Variance ----------
@frappe.whitelist()
def get_yoy_variance(fy=None):
	"""Compare selected FY vs previous FY across Income, Expense, Net Surplus, Categories, and TNEB."""
	company, _can_write = _resolve_portal_company()
	fy_label, cur_start, cur_end = _parse_fy(fy)
	cur_yr = int(cur_start[:4])
	prev_start = f"{cur_yr - 1}-04-01"
	prev_end = f"{cur_yr}-03-31"
	prev_label = f"FY {cur_yr - 1}-{str(cur_yr)[-2:]}"

	t = getdate(today())
	now_yr = t.year if t.month >= 4 else t.year - 1
	fy_options = [f"FY {y}-{str(y + 1)[-2:]}" for y in range(now_yr, now_yr - 4, -1)]

	def _fetch_fy(start_dt, end_dt):
		rows = frappe.db.sql(
			"""SELECT acc.account_name, acc.root_type,
			          SUM(gle.credit - gle.debit) AS cr_net,
			          SUM(gle.debit - gle.credit) AS dr_net
			   FROM `tabGL Entry` gle
			   INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company = %s AND gle.is_cancelled = 0
			     AND gle.voucher_type != 'Period Closing Voucher'
			     AND gle.posting_date BETWEEN %s AND %s
			     AND acc.root_type IN ('Income', 'Expense')
			   GROUP BY acc.account_name, acc.root_type""",
			(company, start_dt, end_dt),
			as_dict=True,
		)
		inc, exp = {}, {}
		for r in rows:
			if r.root_type == "Income":
				v = flt(r.cr_net)
				if abs(v) > 0.01:
					inc[r.account_name] = inc.get(r.account_name, 0.0) + v
			else:
				v = flt(r.dr_net)
				if abs(v) > 0.01:
					exp[r.account_name] = exp.get(r.account_name, 0.0) + v
		return inc, exp

	cur_inc, cur_exp = _fetch_fy(cur_start, cur_end)
	prev_inc, prev_exp = _fetch_fy(prev_start, prev_end)

	def _build_variance(cur_map, prev_map):
		keys = sorted(set(cur_map.keys()) | set(prev_map.keys()))
		out = []
		for k in keys:
			cv = round(flt(cur_map.get(k, 0.0)), 2)
			pv = round(flt(prev_map.get(k, 0.0)), 2)
			delta = round(cv - pv, 2)
			pct = round((delta / abs(pv)) * 100.0, 1) if abs(pv) > 0.01 else (100.0 if cv > 0 else 0.0)
			out.append({"category": k, "current": cv, "previous": pv, "delta": delta, "pct": pct})
		out.sort(key=lambda x: -abs(x["current"]))
		return out

	inc_tot = round(sum(cur_inc.values()), 2)
	prev_inc_tot = round(sum(prev_inc.values()), 2)
	exp_tot = round(sum(cur_exp.values()), 2)
	prev_exp_tot = round(sum(prev_exp.values()), 2)

	# TNEB YoY comparison (units & amount by FY using assessment_date for consistency)
	tneb_filters = {"owner_company": company}
	cur_tneb = frappe.get_list(
		"TNEB Meter Reading",
		filters={**tneb_filters, "assessment_date": ["between", [cur_start, cur_end]]},
		fields=["property", "units_consumed", "amount_to_be_paid"],
		limit_page_length=2000,
	)
	prev_tneb = frappe.get_list(
		"TNEB Meter Reading",
		filters={**tneb_filters, "assessment_date": ["between", [prev_start, prev_end]]},
		fields=["property", "units_consumed", "amount_to_be_paid"],
		limit_page_length=2000,
	)
	t_cur = {}
	t_prev = {}
	for r in cur_tneb:
		p = r.property or "Unlinked"
		d = t_cur.setdefault(p, {"units": 0.0, "amount": 0.0})
		d["units"] += flt(r.units_consumed)
		d["amount"] += flt(r.amount_to_be_paid)
	for r in prev_tneb:
		p = r.property or "Unlinked"
		d = t_prev.setdefault(p, {"units": 0.0, "amount": 0.0})
		d["units"] += flt(r.units_consumed)
		d["amount"] += flt(r.amount_to_be_paid)
	tneb_rows = []
	for p in sorted(set(t_cur.keys()) | set(t_prev.keys())):
		cu = round(t_cur.get(p, {}).get("units", 0.0), 1)
		pu = round(t_prev.get(p, {}).get("units", 0.0), 1)
		ca = round(t_cur.get(p, {}).get("amount", 0.0), 2)
		pa = round(t_prev.get(p, {}).get("amount", 0.0), 2)
		pct_a = round(((ca - pa) / pa) * 100.0, 1) if pa > 0 else (100.0 if ca > 0 else 0.0)
		tneb_rows.append({"property": p, "cur_units": cu, "prev_units": pu, "cur_amount": ca, "prev_amount": pa, "amount_pct": pct_a})
	tneb_rows.sort(key=lambda x: -x["cur_amount"])

	return {
		"ok": True,
		"fy": fy_label,
		"prev_fy": prev_label,
		"fy_options": fy_options,
		"summary": {
			"cur_income": inc_tot,
			"prev_income": prev_inc_tot,
			"income_pct": round(((inc_tot - prev_inc_tot) / abs(prev_inc_tot)) * 100.0, 1) if prev_inc_tot else (100.0 if inc_tot > 0 else 0.0),
			"cur_expense": exp_tot,
			"prev_expense": prev_exp_tot,
			"expense_pct": round(((exp_tot - prev_exp_tot) / abs(prev_exp_tot)) * 100.0, 1) if prev_exp_tot else (100.0 if exp_tot > 0 else 0.0),
			"cur_surplus": round(inc_tot - exp_tot, 2),
			"prev_surplus": round(prev_inc_tot - prev_exp_tot, 2),
		},
		"expense_variance": _build_variance(cur_exp, prev_exp)[:30],
		"income_variance": _build_variance(cur_inc, prev_inc)[:25],
		"tneb_variance": tneb_rows[:25],
	}


# ---------- 2. Smart Receipt OCR Auto-Fill ----------
def _extract_receipt_fields(text):
	"""Heuristic parser extracting amount, ISO date, and vendor/description from receipt OCR text."""
	lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
	amount = None
	# Prefer lines mentioning Total / Grand Total / Payable / Amount Paid
	for ln in lines:
		if re.search(r"\b(grand\s*total|net\s*payable|amount\s*paid|total\s*amount|total\s*due|total)\b", ln, re.I):
			nums = re.findall(r"(?:₹|Rs\.?|INR)?\s*([\d,]+\.\d{2}|\d[\d,]{2,})", ln, re.I)
			if nums:
				cand = flt(nums[-1].replace(",", ""))
				if cand > 0:
					amount = round(cand, 2)
					break
	if amount is None:
		all_dec = [flt(n.replace(",", "")) for n in re.findall(r"([\d,]+\.\d{2})", text or "")]
		all_dec = [x for x in all_dec if 1 <= x <= 10_000_000]
		if all_dec:
			amount = round(max(all_dec), 2)

	iso_date = None
	import datetime as _dt
	m_iso = re.search(r"\b(20\d{2})[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])\b", text or "")
	if m_iso:
		try:
			iso_date = _dt.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))).isoformat()
		except ValueError:
			iso_date = None
	if not iso_date:
		m_dmy = re.search(r"\b(0?[1-9]|[12]\d|3[01])[-/](0?[1-9]|1[0-2])[-/](20\d{2})\b", text or "")
		if m_dmy:
			try:
				iso_date = _dt.date(int(m_dmy.group(3)), int(m_dmy.group(2)), int(m_dmy.group(1))).isoformat()
			except ValueError:
				iso_date = None

	vendor = ""
	for ln in lines[:8]:
		if len(ln) >= 3 and not re.search(r"^(tax\s*invoice|invoice|receipt|bill|gstin|date|phone|tel|www|http)", ln, re.I):
			vendor = re.sub(r"\s+", " ", ln)[:70]
			break

	return {"amount": amount, "date": iso_date, "description": vendor}


@frappe.whitelist(methods=["POST"])
def scan_receipt_for_autofill(filename, content_base64):
	"""Run local OCR (tesseract / pdfplumber) on an uploaded image or PDF receipt to suggest amount, date & vendor."""
	_company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	raw_b64 = str(content_base64 or "").split(",")[-1]
	if len(raw_b64) > 14 * 1024 * 1024:
		frappe.throw(_("Receipt exceeds 10 MB limit."))
	try:
		data = base64.b64decode(raw_b64, validate=True)
	except Exception:
		frappe.throw(_("Invalid base64 receipt content."))
	if not data or len(data) > 10 * 1024 * 1024:
		frappe.throw(_("Receipt must be non-empty and under 10 MB."))

	fname = str(filename or "").strip().lower()
	allowed_exts = (".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff")
	if not any(fname.endswith(ext) for ext in allowed_exts):
		frappe.throw(_("Unsupported receipt file type. Allowed: PDF, PNG, JPG, WEBP, TIFF."))
	text = ""
	engine = ""
	try:
		if fname.endswith(".pdf"):
			import pdfplumber
			with pdfplumber.open(io.BytesIO(data)) as pdf:
				text = "\n".join((p.extract_text() or "") for p in pdf.pages[:3])
				engine = "pdfplumber"
				if not text.strip() and pdf.pages:
					import pytesseract
					img = pdf.pages[0].to_image(resolution=180).original
					text = pytesseract.image_to_string(img, timeout=15)
					engine = "pdfplumber+tesseract"
		else:
			import pytesseract
			from PIL import Image
			Image.MAX_IMAGE_PIXELS = 25_000_000
			img = Image.open(io.BytesIO(data))
			text = pytesseract.image_to_string(img, timeout=15)
			engine = "tesseract"
	except Exception as e:
		return {"ok": False, "message": f"OCR failed: {e}"}

	parsed = _extract_receipt_fields(text)
	return {
		"ok": True,
		"engine": engine,
		"amount": parsed["amount"],
		"date": parsed["date"],
		"description": parsed["description"],
		"preview_text": text.strip()[:400],
	}


# ---------- 3. 90-Day Rule Replay Simulator ----------
@frappe.whitelist()
def simulate_rule_replay_90d(pattern, days=90, case_sensitive=0):
	"""Simulate a keyword/regex pattern against the last N days of Statement Staged Rows & Journal Entries."""
	company, _can_write = _resolve_portal_company()
	pat = str(pattern or "").strip()
	if not pat:
		return {"ok": False, "message": "Enter a trigger keyword or pattern to replay."}
	if len(pat) > 120:
		return {"ok": False, "message": "Pattern must be 120 characters or fewer."}
	horizon = max(7, min(365, cint(days or 90)))
	since_dt = str(add_days(getdate(today()), -horizon))

	flags = 0 if cint(case_sensitive) else re.I
	use_timeout_regex = False
	rx = None
	is_regex = False
	try:
		import regex as _regex_mod
		rx = _regex_mod.compile(pat, flags)
		is_regex = True
		use_timeout_regex = True
	except ImportError:
		# Reject nested/alternation quantifiers that can trigger catastrophic backtracking in stdlib re
		has_nested_quant = bool(re.search(r"\([^)]*([+*]|\{\d*,?\d*\})[^)]*\)\s*([+*?]|\{\d*,?\d*\})", pat))
		has_alt_quant = bool(re.search(r"\([^)]*\|[^)]*\)\s*([+*]|\{\d*,?\d*\})", pat))
		has_backref = bool(re.search(r"\\[1-9]", pat))
		if has_nested_quant or has_alt_quant or has_backref:
			return {"ok": False, "message": "Unsafe regex pattern rejected (nested/alternation quantifier or backreference). Use a simpler pattern."}
		try:
			rx = re.compile(pat, flags)
			is_regex = True
		except re.error:
			rx = None
			is_regex = False
	except Exception:
		rx = None
		is_regex = False

	def _matches(txt):
		s = str(txt or "")[:500]
		if is_regex and rx:
			try:
				if use_timeout_regex:
					return bool(rx.search(s, timeout=0.05))
				return bool(rx.search(s))
			except TimeoutError:
				return False
			except Exception:
				pass
		return (pat in s) if cint(case_sensitive) else (pat.lower() in s.lower())

	sr_rows = frappe.db.sql(
		"""SELECT sr.tx_date, sr.tx_type, sr.amount, sr.narration, sr.target_account, sr.suggested_account, sr.stage_status, sr.notes
		   FROM `tabStatement Staged Row` sr
		   INNER JOIN `tabEmail Statement Log` log ON log.name = sr.parent
		   WHERE log.company = %s AND sr.tx_date >= %s
		   ORDER BY sr.tx_date DESC
		   LIMIT 2000""",
		(company, since_dt),
		as_dict=True,
	)

	matched = []
	matched_count = 0
	total_amt = 0.0
	conflict_count = 0
	for r in sr_rows:
		if _matches(r.narration):
			matched_count += 1
			amt = flt(r.amount)
			total_amt += amt
			has_existing_rule = bool(r.notes and "Rule:" in str(r.notes))
			if has_existing_rule:
				conflict_count += 1
			if len(matched) < 25:
				matched.append({
					"date": str(r.tx_date),
					"type": r.tx_type,
					"amount": round(amt, 2),
					"narration": (r.narration or "")[:90],
					"current_account": r.suggested_account or "Unmatched",
					"status": r.stage_status,
					"existing_rule": (r.notes or "")[:50] if has_existing_rule else "",
				})

	return {
		"ok": True,
		"pattern": pat,
		"days": horizon,
		"scanned_rows": len(sr_rows),
		"matched_count": matched_count,
		"total_amount": round(total_amt, 2),
		"conflict_count": conflict_count,
		"samples": matched,
	}


# ---------- 4. Monthly Household Snapshot Preview / Send ----------
@frappe.whitelist()
def preview_monthly_snapshot():
	"""Return HTML preview of the monthly household snapshot email for the locked company."""
	from family_erp.tasks.digest import build_monthly_snapshot_html
	company, _can_write = _resolve_portal_company()
	res = build_monthly_snapshot_html(company)
	return {"ok": True, "company": company, "subject": res["subject"], "html": res["html"]}


@frappe.whitelist(methods=["POST"])
def send_monthly_snapshot_now():
	"""Email the monthly household snapshot immediately to enabled Family Portal Users."""
	from family_erp.api.portal_common import require_system_manager
	from family_erp.tasks.digest import send_monthly_snapshot

	company = require_system_manager("Only System Managers can send the monthly snapshot email.")
	return send_monthly_snapshot(company=company)
