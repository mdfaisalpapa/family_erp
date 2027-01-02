# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Utility APIs: CSV exports, FY tax summary, family dues summary, duplicate JE scanner, TNEB anomalies, and manual statement upload."""

import base64
import csv
import hashlib
import io

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, now_datetime, today

from family_erp.api.portal_common import (
	escape_like as _escape_like,
	resolve_portal_company as _resolve_portal_company,
)
from family_erp.setup.permissions import has_cross_company_property_access


def _safe_csv_cell(val):
	if isinstance(val, str) and val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
		return "'" + val
	return val


def _csv_response(filename, headers, rows):
	buf = io.StringIO()
	writer = csv.writer(buf)
	writer.writerow([_safe_csv_cell(h) for h in headers])
	for r in rows:
		writer.writerow([_safe_csv_cell(c) for c in r])
	frappe.local.response.filename = filename
	frappe.local.response.filecontent = buf.getvalue().encode("utf-8-sig")
	frappe.local.response.type = "download"


@frappe.whitelist()
def export_transactions_csv(from_date=None, to_date=None, tx_type=None, search=None, search_mode="or"):
	"""Download filtered Journal Entry lines for the user's locked company as CSV."""
	company, _can_write = _resolve_portal_company()
	where = ["je.company = %s", "je.docstatus = 1"]
	params = [company]
	if from_date:
		where.append("je.posting_date >= %s")
		params.append(str(from_date))
	if to_date:
		where.append("je.posting_date <= %s")
		params.append(str(to_date))
	search_terms = [t.strip() for t in str(search or "").split(",") if t.strip()]
	if search_terms:
		joiner = " AND " if str(search_mode or "or").strip().lower() == "and" else " OR "
		term_clauses = []
		for term in search_terms:
			like = f"%{_escape_like(term)}%"
			term_clauses.append(
				"(COALESCE(je.user_remark, '') LIKE %s ESCAPE '\\\\' OR COALESCE(je.remark, '') LIKE %s ESCAPE '\\\\' OR je.name LIKE %s ESCAPE '\\\\' OR COALESCE(je._user_tags, '') LIKE %s ESCAPE '\\\\' OR jea.account LIKE %s ESCAPE '\\\\')"
			)
			params.extend([like, like, like, like, like])
		where.append("(" + joiner.join(term_clauses) + ")")

	tx_type_filter = str(tx_type or "").strip()
	if tx_type_filter and tx_type_filter.lower() != "all":
		from family_erp.api.portal import _hydrate_je_list

		# Filter at JE level first so line-level LIMIT never drops matching JEs or splits a JE in half
		je_rows = frappe.db.sql(
			f"""SELECT DISTINCT je.name, je.posting_date, je.user_remark, je.remark, je._user_tags
			    FROM `tabJournal Entry` je
			    INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
			    WHERE {' AND '.join(where)}
			    ORDER BY je.posting_date DESC, je.name DESC
			    LIMIT 5000""",
			tuple(params),
			as_dict=True,
		)
		allowed_vouchers = [
			h["name"]
			for h in _hydrate_je_list(je_rows)
			if (h.get("tx_type") or "").lower() == tx_type_filter.lower()
		]
		rows = []
		if allowed_vouchers:
			rows = frappe.db.sql(
				"""SELECT je.posting_date, je.name, je.voucher_type, je.cheque_no,
				          jea.account, jea.debit_in_account_currency, jea.credit_in_account_currency,
				          je.user_remark
				   FROM `tabJournal Entry` je
				   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
				   WHERE je.company = %s AND je.name IN %s
				   ORDER BY je.posting_date DESC, je.name DESC""",
				(company, tuple(allowed_vouchers)),
				as_list=True,
			)
	else:
		# Fetch up to 5000 complete JEs so lines of a single JE are never truncated mid-voucher
		je_names = frappe.db.sql(
			f"""SELECT je.name
			    FROM `tabJournal Entry` je
			    INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
			    WHERE {' AND '.join(where)}
			    GROUP BY je.name, je.posting_date
			    ORDER BY je.posting_date DESC, je.name DESC
			    LIMIT 5000""",
			tuple(params),
			pluck=True,
		)
		rows = []
		if je_names:
			rows = frappe.db.sql(
				"""SELECT je.posting_date, je.name, je.voucher_type, je.cheque_no,
				          jea.account, jea.debit_in_account_currency, jea.credit_in_account_currency,
				          je.user_remark
				   FROM `tabJournal Entry` je
				   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
				   WHERE je.company = %s AND je.name IN %s
				   ORDER BY je.posting_date DESC, je.name DESC""",
				(company, tuple(je_names)),
				as_list=True,
			)
	_csv_response(
		f"transactions_{company.replace(' ', '_')}_{today()}.csv",
		["Date", "Voucher", "Type", "Ref/Cheque", "Account", "Debit", "Credit", "Description"],
		rows,
	)


def _short_narration(raw):
	"""Return clean, screen-style summary narration (matching portal parseTxNarration)."""
	import re

	s = str(raw or "").strip()
	if not s:
		return ""
	s = re.sub(r"^(?:QE|FT)-\d{4}-\d+\s*:\s*", "", s, flags=re.I)
	s = re.sub(r"\[(?:Code|PIN|Valid Till|Ref|Check Amazon Orders|Time|Firefly)[^\]]*\]", "", s, flags=re.I)
	s = re.sub(r"\s+", " ", s).strip()
	m_upi = re.match(r"^UPI[-/]([A-Za-z0-9]+)/([^/]+)/([^/]+)(?:/([^/]*))?(?:/([^/]*))?", s, flags=re.I)
	if m_upi:
		party = (m_upi.group(3) or "").strip()
		vpa = (m_upi.group(5) or "").strip()
		clean_vpa = vpa if (vpa and not re.match(r"^(?:UPI|NA|N/A|\d+)$", vpa, flags=re.I)) else ""
		if party:
			s = f"UPI · {party}" + (f" ({clean_vpa})" if clean_vpa else "")
	else:
		m_rail = re.match(r"^(IMPS|NEFT|RTGS)/(?:(?:CR|DR)/)?([A-Za-z0-9]{6,})/([^/]+)", s, flags=re.I)
		if m_rail and (m_rail.group(3) or "").strip():
			s = f"{m_rail.group(1).upper()} · {m_rail.group(3).strip()}"
	if " | " in s:
		first = s.split(" | ", 1)[0].strip()
		if len(first) >= 12:
			s = first
	s = re.sub(r"^[\s\-|:;,]+|[\s\-|:;,]+$", "", s)
	s = re.sub(r"\s+", " ", s).strip() or str(raw or "").strip()
	if len(s) > 110:
		cut = s[:110]
		sp = cut.rfind(" ")
		s = (cut[:sp] if sp > 60 else cut).rstrip(" -|:;,") + "…"
	return s


def _fetch_account_statement_rows(company, account, from_date=None, to_date=None):
	"""Return (opening_bal, rows, closing_bal) with full Journal Entry narration and running balance."""
	opening_bal = 0.0
	if from_date:
		op_row = frappe.db.sql(
			"""SELECT COALESCE(SUM(debit - credit), 0) AS bal
			   FROM `tabGL Entry`
			   WHERE company = %s AND account = %s AND is_cancelled = 0 AND posting_date < %s""",
			(company, account, str(from_date)),
			as_dict=True,
		)
		opening_bal = flt(op_row[0].bal) if op_row else 0.0

	where = ["gle.company = %s", "gle.account = %s", "gle.is_cancelled = 0"]
	params = [company, account]
	if from_date:
		where.append("gle.posting_date >= %s")
		params.append(str(from_date))
	if to_date:
		where.append("gle.posting_date <= %s")
		params.append(str(to_date))

	raw_rows = frappe.db.sql(
		f"""SELECT gle.posting_date, gle.voucher_type, gle.voucher_no, gle.against,
		           COALESCE(je.cheque_no, '') AS ref_no,
		           COALESCE(
		               NULLIF(TRIM(je.user_remark), ''),
		               CASE WHEN gle.remarks IS NOT NULL AND gle.remarks != '' AND gle.remarks != 'No Remarks' THEN TRIM(gle.remarks) ELSE '' END,
		               ''
		           ) AS narration,
		           gle.debit, gle.credit
		    FROM `tabGL Entry` gle
		    LEFT JOIN `tabJournal Entry` je
		           ON gle.voucher_type = 'Journal Entry' AND je.name = gle.voucher_no
		    WHERE {' AND '.join(where)}
		    ORDER BY gle.posting_date ASC, gle.creation ASC
		    LIMIT 10000""",
		tuple(params),
		as_dict=True,
	)
	bal = opening_bal
	rows = []
	for r in raw_rows:
		dr = flt(r.debit)
		cr = flt(r.credit)
		bal = round(bal + dr - cr, 2)
		rows.append({
			"posting_date": str(r.posting_date),
			"voucher_type": r.voucher_type or "",
			"voucher_no": r.voucher_no or "",
			"against": r.against or "",
			"ref_no": r.ref_no or "",
			"narration": _short_narration(r.narration),
			"debit": dr,
			"credit": cr,
			"balance": bal,
		})
	return round(opening_bal, 2), rows, round(bal, 2)


@frappe.whitelist()
def export_account_statement_csv(account, from_date=None, to_date=None):
	"""Download GL statement for a single Account inside the user's locked company (with full narration)."""
	company, _can_write = _resolve_portal_company()
	acc_company = frappe.db.get_value("Account", account, "company")
	if not acc_company or acc_company != company:
		frappe.throw(_("Account does not belong to your company."), frappe.PermissionError)

	_opening, rows, _closing = _fetch_account_statement_rows(company, account, from_date=from_date, to_date=to_date)
	csv_rows = [
		[r["posting_date"], r["voucher_type"], r["voucher_no"], r["against"], r["ref_no"], r["narration"], r["debit"], r["credit"], r["balance"]]
		for r in rows
	]
	safe_acc = "".join(c if c.isalnum() else "_" for c in account)[:40]
	_csv_response(
		f"statement_{safe_acc}_{today()}.csv",
		["Date", "Voucher Type", "Voucher No", "Against", "Ref/Cheque", "Narration", "Debit", "Credit", "Balance"],
		csv_rows,
	)


@frappe.whitelist()
def export_account_statement_pdf(account, from_date=None, to_date=None):
	"""Download formatted PDF statement for a single Account inside the user's locked company."""
	from html import escape

	company, _can_write = _resolve_portal_company()
	acc_company = frappe.db.get_value("Account", account, "company")
	if not acc_company or acc_company != company:
		frappe.throw(_("Account does not belong to your company."), frappe.PermissionError)

	opening, rows, closing = _fetch_account_statement_rows(company, account, from_date=from_date, to_date=to_date)
	tot_dr = sum(r["debit"] for r in rows)
	tot_cr = sum(r["credit"] for r in rows)
	period = f"{from_date or 'Beginning'} to {to_date or today()}"

	tr_html = "".join(
		f"""<tr>
			<td style="white-space:nowrap;">{escape(r['posting_date'])}</td>
			<td style="white-space:nowrap;">{escape(r['voucher_no'])}</td>
			<td>{escape(r['against'])}</td>
			<td>{escape(r['narration'])}{(' [' + escape(r['ref_no']) + ']') if r['ref_no'] and r['ref_no'] not in r['narration'] else ''}</td>
			<td style="text-align:right;white-space:nowrap;">{f"{r['debit']:,.2f}" if r['debit'] else ''}</td>
			<td style="text-align:right;white-space:nowrap;">{f"{r['credit']:,.2f}" if r['credit'] else ''}</td>
			<td style="text-align:right;white-space:nowrap;">{r['balance']:,.2f}</td>
		</tr>"""
		for r in rows
	)
	html = f"""<!doctype html><html><head><meta charset="utf-8"><style>
		body {{ font-family: Arial, Helvetica, sans-serif; font-size: 9px; color: #111827; margin: 14px; }}
		h2 {{ margin: 0 0 2px; font-size: 14px; }}
		.meta {{ color: #4b5563; font-size: 9px; margin-bottom: 10px; }}
		table {{ width: 100%; border-collapse: collapse; }}
		th, td {{ border: 1px solid #d1d5db; padding: 4px 5px; vertical-align: top; text-align: left; }}
		th {{ background: #f3f4f6; font-weight: 700; font-size: 8.5px; }}
		.totals td {{ background: #f9fafb; font-weight: 700; }}
	</style></head><body>
		<h2>{escape(account)}</h2>
		<div class="meta">{escape(company)} &nbsp;|&nbsp; Period: {escape(period)} &nbsp;|&nbsp; Opening: ₹{opening:,.2f} &nbsp;|&nbsp; Closing: ₹{closing:,.2f} &nbsp;|&nbsp; Entries: {len(rows)}</div>
		<table>
			<thead><tr>
				<th>Date</th><th>Voucher</th><th>Against</th><th>Narration</th>
				<th style="text-align:right;">Debit</th><th style="text-align:right;">Credit</th><th style="text-align:right;">Balance</th>
			</tr></thead>
			<tbody>
				{tr_html or '<tr><td colspan="7" style="text-align:center;color:#6b7280;">No entries in selected period.</td></tr>'}
				<tr class="totals">
					<td colspan="4" style="text-align:right;">Totals / Closing Balance</td>
					<td style="text-align:right;">{tot_dr:,.2f}</td>
					<td style="text-align:right;">{tot_cr:,.2f}</td>
					<td style="text-align:right;">{closing:,.2f}</td>
				</tr>
			</tbody>
		</table>
	</body></html>"""
	import pdfkit

	pdf_bytes = pdfkit.from_string(
		html,
		False,
		options={
			"orientation": "Landscape",
			"page-size": "A4",
			"margin-top": "8mm",
			"margin-bottom": "8mm",
			"margin-left": "8mm",
			"margin-right": "8mm",
			"encoding": "UTF-8",
			"quiet": "",
		},
	)
	safe_acc = "".join(c if c.isalnum() else "_" for c in account)[:40]
	frappe.local.response.filename = f"statement_{safe_acc}_{today()}.pdf"
	frappe.local.response.filecontent = pdf_bytes
	frappe.local.response.type = "download"


@frappe.whitelist()
def export_tneb_csv(owner_company=None):
	"""Download TNEB Meter Readings scoped by role & User Permissions."""
	from family_erp.setup.tenant_permissions import get_property_accessible_companies

	portal_company, _can_write = _resolve_portal_company()
	allowed_prop_cos = get_property_accessible_companies()
	filters = {}
	if has_cross_company_property_access():
		if owner_company:
			c_list = [c.strip() for c in str(owner_company).split(",") if c.strip()]
			if allowed_prop_cos is not None:
				c_list = [c for c in c_list if c in allowed_prop_cos]
			if len(c_list) == 1:
				filters["owner_company"] = c_list[0]
			elif c_list:
				filters["owner_company"] = ["in", c_list]
			elif allowed_prop_cos is not None:
				filters["owner_company"] = "__none__"
		elif allowed_prop_cos is not None:
			filters["owner_company"] = ["in", allowed_prop_cos] if allowed_prop_cos else portal_company
	elif portal_company:
		filters["owner_company"] = portal_company

	rows = frappe.get_list(
		"TNEB Meter Reading",
		filters=filters,
		fields=[
			"assessment_date", "due_date", "owner_company", "property", "meter_label",
			"service_no", "consumer_name", "kwh_reading", "units_consumed",
			"amount_to_be_paid", "amount_paid", "payment_status", "receipt_no",
		],
		order_by="assessment_date desc, service_no asc",
		limit_page_length=5000,
	)
	out = [
		[
			r.assessment_date, r.due_date, r.owner_company, r.property, r.meter_label,
			r.service_no, r.consumer_name, r.kwh_reading, r.units_consumed,
			r.amount_to_be_paid, r.amount_paid, r.payment_status, r.receipt_no,
		]
		for r in rows
	]
	_csv_response(
		f"tneb_readings_{today()}.csv",
		["Assessment Date", "Due Date", "Owner", "Property", "Meter", "Service No", "Consumer", "KWH", "Units", "Bill Amount", "Paid", "Status", "Receipt"],
		out,
	)


@frappe.whitelist()
def export_rent_bills_csv(owner_company=None):
	"""Download Tenant Monthly Bills scoped by role & User Permissions."""
	from family_erp.setup.tenant_permissions import get_property_accessible_companies

	portal_company, _can_write = _resolve_portal_company()
	allowed_prop_cos = get_property_accessible_companies()
	filters = {}
	if has_cross_company_property_access():
		if owner_company:
			c_list = [c.strip() for c in str(owner_company).split(",") if c.strip()]
			if allowed_prop_cos is not None:
				c_list = [c for c in c_list if c in allowed_prop_cos]
			if len(c_list) == 1:
				filters["owner_company"] = c_list[0]
			elif c_list:
				filters["owner_company"] = ["in", c_list]
			elif allowed_prop_cos is not None:
				filters["owner_company"] = "__none__"
		elif allowed_prop_cos is not None:
			filters["owner_company"] = ["in", allowed_prop_cos] if allowed_prop_cos else portal_company
	elif portal_company:
		filters["owner_company"] = portal_company

	rows = frappe.get_list(
		"Tenant Monthly Bill",
		filters=filters,
		fields=[
			"billing_month", "posting_date", "owner_company", "property", "tenant",
			"rent_amount", "eb_units", "eb_amount", "water_amount", "other_charges",
			"total_amount", "sales_invoice", "docstatus",
		],
		order_by="billing_month desc, posting_date desc",
		limit_page_length=5000,
	)
	status_lbl = {0: "Draft", 1: "Submitted", 2: "Cancelled"}
	out = [
		[
			r.billing_month, r.posting_date, r.owner_company, r.property, r.tenant,
			r.rent_amount, r.eb_units, r.eb_amount, r.water_amount, r.other_charges,
			r.total_amount, r.sales_invoice, status_lbl.get(r.docstatus, str(r.docstatus)),
		]
		for r in rows
	]
	_csv_response(
		f"rent_bills_{today()}.csv",
		["Month", "Posting Date", "Owner", "Property", "Tenant", "Rent", "EB Units", "EB Amount", "Water", "Other", "Total", "Sales Invoice", "Status"],
		out,
	)


@frappe.whitelist()
def get_fy_tax_summary(fy_start_year=None):
	"""Aggregate Indian FY (Apr–Mar) income, expenses, and tax-relevant tag totals."""
	company, _can_write = _resolve_portal_company()
	t_dt = getdate(today())
	default_fy = t_dt.year if t_dt.month >= 4 else t_dt.year - 1
	fy = cint(fy_start_year) if fy_start_year not in (None, "") else default_fy
	if fy < 2000 or fy > 2100:
		frappe.throw(_("Invalid financial year: {0}").format(fy_start_year), frappe.ValidationError)
	s_date = f"{fy}-04-01"
	e_date = f"{fy + 1}-03-31"

	cat_rows = frappe.db.sql(
		"""SELECT a.root_type, a.account_name, gle.account,
		          COALESCE(SUM(gle.debit - gle.credit), 0) AS net_dr
		   FROM `tabGL Entry` gle
		   INNER JOIN `tabAccount` a ON a.name = gle.account
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND gle.voucher_type != 'Period Closing Voucher'
		     AND a.root_type IN ('Income', 'Expense') AND a.is_group = 0
		     AND gle.posting_date BETWEEN %s AND %s
		   GROUP BY a.root_type, a.account_name, gle.account
		   ORDER BY a.root_type ASC, ABS(COALESCE(SUM(gle.debit - gle.credit), 0)) DESC""",
		(company, s_date, e_date),
		as_dict=True,
	)

	tag_rows = frappe.db.sql(
		"""SELECT tl.tag,
		          COUNT(DISTINCT je.name) AS tx_count,
		          COALESCE(SUM(
		            CASE
		              WHEN a.root_type = 'Expense' THEN (jea.debit - jea.credit)
		              WHEN a.root_type = 'Income' THEN (jea.credit - jea.debit)
		              ELSE 0
		            END
		          ), 0) AS total_amount
		   FROM `tabTag Link` tl
		   INNER JOIN `tabJournal Entry` je ON je.name = tl.document_name
		   LEFT JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
		   LEFT JOIN `tabAccount` a ON a.name = jea.account
		   WHERE tl.document_type = 'Journal Entry'
		     AND je.company = %s AND je.docstatus = 1
		     AND je.posting_date BETWEEN %s AND %s
		   GROUP BY tl.tag
		   ORDER BY total_amount DESC""",
		(company, s_date, e_date),
		as_dict=True,
	)

	income_items = [
		{"account": r.account, "account_name": r.account_name, "amount": round(-flt(r.net_dr), 2)}
		for r in cat_rows
		if r.root_type == "Income" and abs(flt(r.net_dr)) > 0.005
	]
	expense_items = [
		{"account": r.account, "account_name": r.account_name, "amount": round(flt(r.net_dr), 2)}
		for r in cat_rows
		if r.root_type == "Expense" and abs(flt(r.net_dr)) > 0.005
	]
	total_inc = round(sum(-flt(r.net_dr) for r in cat_rows if r.root_type == "Income"), 2)
	total_exp = round(sum(flt(r.net_dr) for r in cat_rows if r.root_type == "Expense"), 2)
	return {
		"ok": True,
		"company": company,
		"fy_label": f"FY {fy}-{str(fy + 1)[-2:]}",
		"from_date": s_date,
		"to_date": e_date,
		"total_income": total_inc,
		"total_expense": total_exp,
		"net_surplus": round(total_inc - total_exp, 2),
		"income": income_items[:15],
		"expense": expense_items[:20],
		"tags": [
			{"tag": r.tag, "tx_count": int(r.tx_count or 0), "amount": round(flt(r.total_amount or 0), 2)}
			for r in tag_rows
		],
	}


@frappe.whitelist()
def get_family_dues_summary():
	"""Return live inter-family clearing account balances for one-click settlement."""
	from family_erp.utils.family_group import get_group_settings_for_company

	company, can_write = _resolve_portal_company()
	settings = get_group_settings_for_company(company)
	candidates = []
	for m in (settings.company_mappings or []):
		acct = (m.primary_clearing_account or "").strip()
		if acct:
			candidates.append((m.family_company, acct))
	valid_accts = set()
	bal_map = {}
	if candidates:
		acct_names = tuple({a for _, a in candidates})
		valid_accts = set(
			frappe.get_all(
				"Account",
				filters={"name": ["in", list(acct_names)], "company": company},
				pluck="name",
			)
		)
		if valid_accts:
			for r in frappe.db.sql(
				"""SELECT account, COALESCE(SUM(debit - credit), 0) AS bal
				   FROM `tabGL Entry`
				   WHERE company = %s AND account IN %s AND is_cancelled = 0
				   GROUP BY account""",
				(company, tuple(valid_accts)),
				as_dict=True,
			):
				bal_map[r.account] = round(flt(r.bal or 0), 2)

	out = []
	for fam_co, acct in candidates:
		if acct not in valid_accts:
			continue
		bal = bal_map.get(acct, 0.0)
		out.append(
			{
				"family_company": fam_co,
				"clearing_account": acct,
				"balance": bal,
				"direction": "They owe you" if bal > 0 else ("You owe them" if bal < 0 else "Settled"),
			}
		)
	return {"ok": True, "company": company, "can_write": can_write, "dues": out}


@frappe.whitelist()
def scan_duplicate_journal_entries(days=90):
	"""Detect possible duplicate submitted Journal Entries (same account, side, amount within +/- 1 day)."""
	company, can_write = _resolve_portal_company()
	days_i = max(7, min(cint(days or 90), 365))
	since = add_days(today(), -days_i)

	rows = frappe.db.sql(
		"""SELECT je.name, je.posting_date, je.user_remark, jea.account,
		          jea.debit_in_account_currency AS dr, jea.credit_in_account_currency AS cr
		   FROM `tabJournal Entry` je
		   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
		   WHERE je.company = %s AND je.docstatus = 1 AND je.posting_date >= %s
		     AND (jea.debit_in_account_currency > 0 OR jea.credit_in_account_currency > 0)
		   ORDER BY jea.account, je.posting_date ASC""",
		(company, since),
		as_dict=True,
	)

	buckets = {}
	for r in rows:
		side = "DR" if flt(r.dr) > 0 else "CR"
		amt = round(flt(r.dr) if side == "DR" else flt(r.cr), 2)
		buckets.setdefault((r.account, side, amt), []).append(r)

	dups = []
	seen_pairs = set()
	for (acct, side, amt), items in buckets.items():
		if len(items) < 2:
			continue
		for i in range(len(items) - 1):
			a, b = items[i], items[i + 1]
			if a.name == b.name:
				continue
			diff = abs((getdate(b.posting_date) - getdate(a.posting_date)).days)
			if diff > 1:
				continue
			pair_key = tuple(sorted([a.name, b.name]))
			if pair_key in seen_pairs:
				continue
			seen_pairs.add(pair_key)
			dups.append(
				{
					"account": acct,
					"side": side,
					"amount": amt,
					"date_diff": diff,
					"je_a": a.name,
					"date_a": str(a.posting_date),
					"remark_a": (a.user_remark or "")[:70],
					"je_b": b.name,
					"date_b": str(b.posting_date),
					"remark_b": (b.user_remark or "")[:70],
				}
			)

	return {"ok": True, "can_write": can_write, "days": days_i, "duplicates": dups[:50]}


@frappe.whitelist()
def get_tneb_anomalies(threshold_pct=40, company=None):
	"""Flag TNEB readings where latest units_consumed exceeds trailing average by > threshold_pct%."""
	portal_company, _can_write = _resolve_portal_company()
	pct_limit = max(10.0, flt(threshold_pct or 40))
	filters = {}
	if company and company != portal_company:
		if has_cross_company_property_access(company=company):
			filters["owner_company"] = company
		else:
			frappe.throw(frappe._("You do not have permission to view another company."), frappe.PermissionError)
	elif company:
		filters["owner_company"] = company
	elif not has_cross_company_property_access() and portal_company:
		filters["owner_company"] = portal_company

	rows = frappe.get_list(
		"TNEB Meter Reading",
		filters=filters,
		fields=["service_no", "property", "meter_label", "owner_company", "assessment_date", "units_consumed", "amount_to_be_paid"],
		order_by="service_no asc, assessment_date desc",
		limit_page_length=2000,
	)
	by_sn = {}
	for r in rows:
		by_sn.setdefault(r.service_no, []).append(r)

	anomalies = []
	for sn, list_r in by_sn.items():
		if len(list_r) < 3:
			continue
		latest = list_r[0]
		baseline = [flt(x.units_consumed or 0) for x in list_r[1:7] if flt(x.units_consumed or 0) > 0]
		if not baseline:
			continue
		avg_u = sum(baseline) / len(baseline)
		cur_u = flt(latest.units_consumed or 0)
		if avg_u <= 0 or cur_u <= 0:
			continue
		spike_pct = ((cur_u - avg_u) / avg_u) * 100.0
		if spike_pct >= pct_limit:
			anomalies.append(
				{
					"service_no": sn,
					"property": latest.property or sn,
					"meter_label": latest.meter_label or "",
					"owner_company": latest.owner_company or "",
					"assessment_date": str(latest.assessment_date),
					"units": round(cur_u, 1),
					"avg_units": round(avg_u, 1),
					"spike_pct": round(spike_pct, 1),
					"amount": round(flt(latest.amount_to_be_paid or 0), 2),
				}
			)

	anomalies.sort(key=lambda x: -x["spike_pct"])
	return {"ok": True, "threshold_pct": pct_limit, "anomalies": anomalies}


@frappe.whitelist(methods=["POST"])
def upload_statement_file(filename, content_b64, statement_rule):
	"""Upload a bank statement PDF/CSV/Excel directly into an Email Statement Log and parse it immediately."""
	import binascii
	import os
	from family_erp.tasks.email_statements import _save_private_attachment, parse_statement_log

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	if not statement_rule or not frappe.db.exists("Statement Email Rule", statement_rule):
		frappe.throw(_("Please select a valid Statement Email Rule."))
	rule_doc = frappe.get_doc("Statement Email Rule", statement_rule)
	if rule_doc.company != company:
		frappe.throw(_("Statement Rule belongs to another company."), frappe.PermissionError)

	clean_name = os.path.basename((filename or "statement.pdf").strip()) or "statement.pdf"
	ext = os.path.splitext(clean_name)[1].lower()
	if ext not in (".pdf", ".csv", ".xls", ".xlsx"):
		frappe.throw(_("Unsupported statement file type: {0}. Allowed: .pdf, .csv, .xls, .xlsx").format(ext or "(none)"))
	if "," in (content_b64 or "") and (content_b64 or "").lstrip().lower().startswith("data:"):
		content_b64 = content_b64.split(",", 1)[1]
	try:
		raw_bytes = base64.b64decode(content_b64 or "", validate=True)
	except (binascii.Error, ValueError):
		frappe.throw(_("Invalid base64 file content."))
	if not raw_bytes:
		frappe.throw(_("Uploaded file is empty."))
	if len(raw_bytes) > 10 * 1024 * 1024:
		frappe.throw(_("Statement file exceeds 10 MB limit."))

	fdoc = _save_private_attachment(clean_name, raw_bytes)
	log_doc = frappe.get_doc(
		{
			"doctype": "Email Statement Log",
			"message_id": f"manual-upload-{now_datetime().strftime('%Y%m%d%H%M%S')}-{frappe.generate_hash(length=6)}",
			"received_on": now_datetime(),
			"from_address": frappe.session.user,
			"subject": f"Manual Upload: {clean_name}",
			"statement_rule": rule_doc.name,
			"company": company,
			"target_account": rule_doc.target_account,
			"status": "Fetched",
			"attachment_file": fdoc.file_url,
			"file_hash": hashlib.sha256(raw_bytes).hexdigest(),
		}
	)
	log_doc.flags.ignore_permissions = True
	log_doc.insert()
	parse_statement_log(log_doc.name)
	refreshed = frappe.get_doc("Email Statement Log", log_doc.name)
	return {
		"ok": True,
		"log_name": refreshed.name,
		"status": refreshed.status,
		"rows_parsed": refreshed.rows_parsed,
		"rows_skipped": refreshed.rows_skipped,
	}


@frappe.whitelist(methods=["POST"])
def bulk_tag_journal_entries(voucher_nos, tag):
	"""Add a tag to multiple submitted Journal Entries strictly within the user's locked company."""
	import json
	from family_erp.utils.tags import apply_tags_to_doc, parse_tags

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if isinstance(voucher_nos, str):
		try:
			voucher_nos = frappe.parse_json(voucher_nos)
		except Exception:
			frappe.throw(_("Invalid JSON in voucher_nos."), frappe.ValidationError)
	if not isinstance(voucher_nos, list) or not voucher_nos:
		frappe.throw(_("Select at least one transaction."))

	tags = parse_tags(tag)
	if not tags:
		frappe.throw(_("Enter at least one tag."))

	clean_names = list(dict.fromkeys(str(v).strip() for v in voucher_nos if str(v).strip()))
	if len(clean_names) > 500:
		frappe.throw(_("Cannot tag more than 500 transactions at once."), frappe.ValidationError)
	jes = frappe.get_all(
		"Journal Entry",
		filters={"name": ["in", clean_names], "company": company, "docstatus": 1},
		pluck="name",
	)
	for je_name in jes:
		apply_tags_to_doc("Journal Entry", je_name, tags)

	return {"ok": True, "updated": len(jes), "tags": tags}


@frappe.whitelist(methods=["POST"])
def bulk_apply_rules_to_jes(voucher_nos):
	"""Re-evaluate active automation rules against selected submitted Journal Entries in the locked company."""
	import json
	from family_erp.api.automation_rules import apply_automation_rules_to_je

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if isinstance(voucher_nos, str):
		try:
			voucher_nos = frappe.parse_json(voucher_nos)
		except Exception:
			frappe.throw(_("Invalid JSON in voucher_nos."), frappe.ValidationError)
	if not isinstance(voucher_nos, list) or not voucher_nos:
		frappe.throw(_("Select at least one transaction."))

	clean_names = list(dict.fromkeys(str(v).strip() for v in voucher_nos if str(v).strip()))
	if len(clean_names) > 500:
		frappe.throw(_("Cannot apply rules to more than 500 transactions at once."), frappe.ValidationError)
	jes = frappe.get_all(
		"Journal Entry",
		filters={"name": ["in", clean_names], "company": company, "docstatus": 1},
		pluck="name",
	)
	matched_count = 0
	for je_name in jes:
		doc = frappe.get_doc("Journal Entry", je_name)
		applied = apply_automation_rules_to_je(doc)
		if applied:
			matched_count += 1

	return {"ok": True, "scanned": len(jes), "matched": matched_count}


@frappe.whitelist()
def get_doc_history(doctype, docname):
	"""Return Frappe Version audit trail for a document scoped to the user's company/role."""
	import json

	allowed = ("Journal Entry", "Property", "Lease Agreement", "Tenant Monthly Bill", "Family Budget Limit")
	doctype = str(doctype or "").strip()
	docname = str(docname or "").strip()
	if doctype not in allowed or not docname:
		frappe.throw(_("Invalid document reference."))

	company, _can_write = _resolve_portal_company()
	if not frappe.db.exists(doctype, docname):
		frappe.throw(_("Document not found."), frappe.DoesNotExistError)

	company_field = "owner_company" if doctype in ("Property", "Lease Agreement", "Tenant Monthly Bill") else "company"
	doc_meta = frappe.db.get_value(doctype, docname, [company_field, "owner", "creation", "modified_by", "modified"], as_dict=True)
	doc_company = doc_meta.get(company_field)
	if doc_company != company:
		if doctype in ("Property", "Lease Agreement", "Tenant Monthly Bill") and has_cross_company_property_access(company=doc_company):
			pass
		else:
			frappe.throw(_("Not permitted to view history for this document."), frappe.PermissionError)

	versions = frappe.get_all(
		"Version",
		filters={"ref_doctype": doctype, "docname": docname},
		fields=["name", "owner", "creation", "data"],
		order_by="creation desc",
		limit_page_length=25,
		ignore_permissions=True,
	)

	events = []
	for v in versions:
		changes = []
		try:
			payload = json.loads(v.data or "{}")
		except Exception:
			payload = {}
		for ch in payload.get("changed") or []:
			if isinstance(ch, list) and len(ch) >= 3:
				changes.append({"field": str(ch[0]), "old": "" if ch[1] is None else str(ch[1]), "new": "" if ch[2] is None else str(ch[2])})
		for row_ev in payload.get("added") or []:
			if isinstance(row_ev, list) and len(row_ev) >= 1:
				changes.append({"field": f"Added {row_ev[0]}", "old": "", "new": "row added"})
		for row_ev in payload.get("removed") or []:
			if isinstance(row_ev, list) and len(row_ev) >= 1:
				changes.append({"field": f"Removed {row_ev[0]}", "old": "row removed", "new": ""})
		if changes:
			events.append({
				"type": "edit",
				"by": v.owner,
				"at": str(v.creation),
				"changes": changes[:15],
			})

	events.append({
		"type": "created",
		"by": doc_meta.get("owner"),
		"at": str(doc_meta.get("creation")),
		"changes": [],
	})
	return {"ok": True, "doctype": doctype, "docname": docname, "events": events}


@frappe.whitelist()
def suggest_payee_defaults(query):
	"""Return last matching Journal Entry and top 3 counter accounts for payee/description auto-fill."""
	company, _can_write = _resolve_portal_company()
	q = str(query or "").strip()
	if len(q) < 2:
		return {"ok": True, "last": None, "top_accounts": []}

	like = f"%{_escape_like(q)}%"
	jes = frappe.db.sql(
		"""SELECT name, posting_date, user_remark
		   FROM `tabJournal Entry`
		   WHERE company = %s AND docstatus = 1
		     AND COALESCE(user_remark, '') LIKE %s ESCAPE '\\\\'
		   ORDER BY posting_date DESC, creation DESC
		   LIMIT 40""",
		(company, like),
		as_dict=True,
	)
	if not jes:
		return {"ok": True, "last": None, "top_accounts": []}

	je_names = [j.name for j in jes]
	lines = frappe.db.sql(
		"""SELECT jea.parent, jea.account, acc.account_name, acc.root_type, acc.account_type,
		          jea.debit_in_account_currency AS debit, jea.credit_in_account_currency AS credit
		   FROM `tabJournal Entry Account` jea
		   INNER JOIN `tabAccount` acc ON acc.name = jea.account
		   WHERE jea.parent IN %s""",
		(tuple(je_names),),
		as_dict=True,
	)
	lines_by_je = {}
	for ln in lines:
		lines_by_je.setdefault(ln.parent, []).append(ln)

	last_match = None
	acct_counts = {}
	for j in jes:
		jlines = lines_by_je.get(j.name) or []
		dr_lines = [l for l in jlines if flt(l.debit) > 0]
		cr_lines = [l for l in jlines if flt(l.credit) > 0]
		if not dr_lines or not cr_lines:
			continue
		from_l = cr_lines[0]
		to_l = dr_lines[0]
		amount = round(sum(flt(l.debit) for l in dr_lines), 2)
		if to_l.root_type == "Expense":
			tx_type = "Expense"
			counter = to_l
		elif from_l.root_type == "Income":
			tx_type = "Income"
			counter = from_l
		else:
			tx_type = "Transfer"
			counter = to_l

		if last_match is None:
			tags_raw = frappe.db.get_value("Journal Entry", j.name, "_user_tags") or ""
			tags = [t.strip() for t in tags_raw.split(",") if t.strip()]
			last_match = {
				"voucher": j.name,
				"posting_date": str(j.posting_date),
				"tx_type": tx_type,
				"amount": amount,
				"from_account": from_l.account,
				"from_account_name": from_l.account_name or from_l.account,
				"to_account": to_l.account,
				"to_account_name": to_l.account_name or to_l.account,
				"description": j.user_remark or "",
				"tags": tags,
			}

		key = counter.account
		if key not in acct_counts:
			acct_counts[key] = {"account": key, "account_name": counter.account_name or key, "count": 0, "tx_type": tx_type}
		acct_counts[key]["count"] += 1

	top_accounts = sorted(acct_counts.values(), key=lambda x: (-x["count"], x["account_name"]))[:3]
	return {"ok": True, "last": last_match, "top_accounts": top_accounts}


@frappe.whitelist(methods=["POST"])
def move_budget_amount(from_budget, to_budget, amount):
	"""Move budget limit amount from a surplus category to an overspent category (YNAB-style)."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	amt = round(flt(amount), 2)
	if amt <= 0:
		frappe.throw(_("Move amount must be greater than zero."))
	if not from_budget or not to_budget or from_budget == to_budget:
		frappe.throw(_("Select two different budgets."))

	# Lock both Family Budget Limit rows in sorted name order to prevent lost-update race conditions
	locked_rows = frappe.db.sql(
		"""SELECT name, company, is_active, period_type, limit_amount
		   FROM `tabFamily Budget Limit`
		   WHERE name IN %s
		   ORDER BY name ASC FOR UPDATE""",
		(tuple(sorted([from_budget, to_budget])),),
		as_dict=True,
	)
	row_map = {r.name: r for r in locked_rows}
	if from_budget not in row_map or to_budget not in row_map:
		frappe.throw(_("One or both budgets were not found."), frappe.DoesNotExistError)

	src = frappe.get_doc("Family Budget Limit", from_budget)
	dst = frappe.get_doc("Family Budget Limit", to_budget)
	if src.company != company or dst.company != company:
		frappe.throw(_("Budgets must belong to your company."), frappe.PermissionError)
	if not src.is_active or not dst.is_active:
		frappe.throw(_("Both budgets must be active to move amounts."))
	if src.period_type != dst.period_type:
		frappe.throw(
			_("Cannot move budget amount between different periods ({0} vs {1}).").format(
				src.period_type, dst.period_type
			)
		)
	if flt(src.limit_amount) < amt:
		frappe.throw(_("Source budget limit ({0}) is less than move amount ({1}).").format(src.limit_amount, amt))

	src.limit_amount = round(flt(src.limit_amount) - amt, 2)
	dst.limit_amount = round(flt(dst.limit_amount) + amt, 2)
	src.flags.ignore_permissions = True
	dst.flags.ignore_permissions = True
	src.save()
	dst.save()
	return {"ok": True, "from_limit": src.limit_amount, "to_limit": dst.limit_amount, "moved": amt}


@frappe.whitelist()
def get_statement_balance_check(log_name, closing_balance=None):
	"""Compare account GL book balance against an entered statement closing balance for reconciliation."""
	company, _can_write = _resolve_portal_company()
	log = frappe.db.get_value(
		"Email Statement Log",
		log_name,
		["name", "company", "target_account", "received_on"],
		as_dict=True,
	)
	if not log:
		frappe.throw(_("Statement Log not found."), frappe.DoesNotExistError)
	if log.company != company:
		frappe.throw(_("Statement Log belongs to another company."), frappe.PermissionError)

	rows = frappe.get_all(
		"Statement Staged Row",
		filters={"parent": log.name},
		fields=["tx_date", "tx_type", "orig_tx_type", "amount", "stage_status", "target_account"],
		ignore_permissions=True,
	)
	target_account = log.target_account or next((r.target_account for r in rows if r.target_account), None)
	if not target_account:
		return {"ok": False, "message": "No target account linked to this statement log."}

	dates = [str(r.tx_date) for r in rows if r.tx_date]
	as_of_date = max(dates) if dates else today()

	acc_root = frappe.db.get_value("Account", target_account, "root_type")
	gl_res = frappe.db.sql(
		"""SELECT COALESCE(SUM(debit - credit), 0) AS net
		   FROM `tabGL Entry`
		   WHERE company = %s AND account = %s AND is_cancelled = 0
		     AND posting_date <= %s""",
		(company, target_account, as_of_date),
		as_dict=True,
	)
	raw_net = flt(gl_res[0].net) if gl_res else 0.0
	is_liability = acc_root == "Liability"
	# For liabilities (credit cards), a positive balance owed is credit - debit
	book_balance = round(-raw_net if is_liability else raw_net, 2)

	def _signed_delta(r):
		amt = flt(r.amount)
		eff = (getattr(r, "orig_tx_type", None) or r.tx_type or "Expense")
		is_inflow = eff in ("Income", "Deposit")
		if is_liability:
			return -amt if is_inflow else amt
		return amt if is_inflow else -amt

	imported_total = round(sum(flt(r.amount) for r in rows if r.stage_status == "Imported"), 2)
	pending_net = round(sum(_signed_delta(r) for r in rows if r.stage_status in ("Pending", "Error")), 2)
	pending_total = round(sum(flt(r.amount) for r in rows if r.stage_status == "Pending"), 2)
	error_total = round(sum(flt(r.amount) for r in rows if r.stage_status == "Error"), 2)
	error_count = sum(1 for r in rows if r.stage_status == "Error")
	skipped_total = round(sum(flt(r.amount) for r in rows if r.stage_status in ("Skipped", "Duplicate")), 2)
	projected_closing = round(book_balance + pending_net, 2)

	expected = flt(closing_balance) if closing_balance not in (None, "") else None
	diff = round(projected_closing - expected, 2) if expected is not None else None
	book_diff = round(book_balance - expected, 2) if expected is not None else None
	return {
		"ok": True,
		"account": target_account,
		"root_type": acc_root,
		"as_of_date": as_of_date,
		"book_balance": book_balance,
		"pending_net": pending_net,
		"projected_closing": projected_closing,
		"expected_closing": expected,
		"diff": diff,
		"book_diff": book_diff,
		"imported_total": imported_total,
		"pending_total": pending_total,
		"error_total": error_total,
		"error_count": error_count,
		"skipped_total": skipped_total,
	}

