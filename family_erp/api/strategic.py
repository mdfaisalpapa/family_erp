# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Strategic-batch APIs: Indian Tax Readiness Pack (80C/80D/24a/24b/80CCD/80G/80TTA), CA Export ZIP bundle, and Manual Asset / Investment Holdings."""

import csv
import io
import json
import re
import uuid
import zipfile
from datetime import date

import frappe
from frappe import _
from frappe.utils import flt, getdate, today

from family_erp.api.portal_common import (
	locked_update_default_json as _locked_update_default_json,
	resolve_portal_company as _resolve_portal_company,
)
from family_erp.setup.permissions import has_cross_company_property_access


def _parse_fy(fy=None):
	"""Return (fy_label, start_date, end_date) for an Indian FY (Apr 1 – Mar 31)."""
	if fy:
		m = re.search(r"(\d{4})", str(fy).strip())
		if m:
			start_year = int(m.group(1))
			if 2000 <= start_year <= 2100:
				end_year = start_year + 1
				return (
					f"FY {start_year}-{str(end_year)[-2:]}",
					f"{start_year}-04-01",
					f"{end_year}-03-31",
				)
	t = getdate(today())
	start_year = t.year if t.month >= 4 else t.year - 1
	end_year = start_year + 1
	return (
		f"FY {start_year}-{str(end_year)[-2:]}",
		f"{start_year}-04-01",
		f"{end_year}-03-31",
	)


_TAX_RULES = [
	("80C", "Section 80C (Investments & Principal)", 150000.0, [
		r"\blic\b", r"\bppf\b", r"\belss\b", r"\bepf\b", r"\bpf\b", r"\b80c\b",
		r"\bsukanya\b", r"\bnsc\b", r"\btuition\b", r"\btax\s*sav", r"\bhome\s*loan\s*principal\b",
	]),
	("80D", "Section 80D (Health Insurance / Mediclaim)", 50000.0, [
		r"\b80d\b", r"\bmediclaim\b", r"\bhealth\s*insur", r"\bmedical\s*insur",
		r"\bstar\s*health\b", r"\bniva\s*bupa\b", r"\bcare\s*health\b",
	]),
	("80CCD(1B)", "Section 80CCD(1B) (NPS)", 50000.0, [
		r"\bnps\b", r"\b80ccd\b", r"\bpran\b",
	]),
	("24(b)", "Section 24(b) (Home Loan Interest)", 200000.0, [
		r"\b24b\b", r"\b24\(b\)\b", r"\bhome\s*loan\s*int", r"\bhousing\s*loan\s*int", r"\bmortgage\s*int",
	]),
	("80G", "Section 80G (Donations & Charity)", 0.0, [
		r"\b80g\b", r"\bdonation\b", r"\bcharity\b", r"\bzakat\b", r"\bcharitable\s+trust\b",
	]),
]


def _classify_tax_bucket(text, root_type):
	low = str(text or "").lower()
	if root_type == "Income":
		if re.search(r"\brent(?:al|s)?\b|\blease\b", low):
			return "RENT_INCOME"
		# 80TTA applies only to savings bank account interest (exclude FD / fixed deposit / term deposit interest)
		if re.search(r"\binterest\b|\bsavings\s*int\b", low) and not re.search(r"\bfd\b|\bfixed\s*deposit\b|\bterm\s*deposit\b|\btdr\b", low):
			return "80TTA"
		return None
	if root_type == "Liability":
		if re.search(r"\bhome\s*loan\s*principal\b|\bhousing\s*loan\s*principal\b|\b80c\b", low):
			return "80C"
		return None
	if re.search(r"\bproperty\s*tax\b|\bmunicipal\b|\bwater\s*tax\b|\bcmwssb\b|\bgcc\b", low):
		return "MUNICIPAL_TAX"
	for code, _label, _cap, pats in _TAX_RULES:
		if any(re.search(p, low) for p in pats):
			return code
	return None


@frappe.whitelist()
def get_indian_tax_pack(fy=None):
	"""Compute section-wise Indian Income Tax readiness summary (80C, 80D, 24a, 24b, 80CCD, 80G, 80TTA)."""
	company, _can_write = _resolve_portal_company()
	fy_label, start_dt, end_dt = _parse_fy(fy)

	# Available FY choices (last 4 + current)
	t = getdate(today())
	cur_yr = t.year if t.month >= 4 else t.year - 1
	fy_options = [f"FY {y}-{str(y + 1)[-2:]}" for y in range(cur_yr, cur_yr - 4, -1)]

	rows = frappe.db.sql(
		"""SELECT gle.voucher_no AS voucher, gle.voucher_type, gle.posting_date,
		          COALESCE(NULLIF(je.user_remark, ''), gle.remarks, '') AS remark,
		          acc.name AS account, acc.account_name, acc.root_type,
		          gle.debit, gle.credit
		   FROM `tabGL Entry` gle
		   INNER JOIN `tabAccount` acc ON acc.name = gle.account
		   LEFT JOIN `tabJournal Entry` je
		     ON gle.voucher_type = 'Journal Entry' AND je.name = gle.voucher_no
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND gle.voucher_type != 'Period Closing Voucher'
		     AND gle.posting_date BETWEEN %s AND %s
		     AND acc.root_type IN ('Income', 'Expense', 'Liability', 'Asset')
		   ORDER BY gle.posting_date ASC""",
		(company, start_dt, end_dt),
		as_dict=True,
	)

	total_income = 0.0
	total_expense = 0.0
	rent_income = 0.0
	municipal_tax = 0.0
	interest_income = 0.0
	buckets = {
		code: {"code": code, "label": label, "cap": cap, "amount": 0.0, "count": 0, "items": []}
		for code, label, cap, _pats in _TAX_RULES
	}
	inc_by_acct = {}
	exp_by_acct = {}

	for r in rows:
		if r.root_type == "Income":
			amt = flt(r.credit) - flt(r.debit)
			if amt == 0:
				continue
			total_income += amt
			inc_by_acct[r.account_name] = inc_by_acct.get(r.account_name, 0.0) + amt
			tag = _classify_tax_bucket(f"{r.account_name} {r.remark}", "Income")
			if tag == "RENT_INCOME":
				rent_income += amt
			elif tag == "80TTA":
				interest_income += amt
		elif r.root_type == "Liability":
			# Home loan principal repayment debits the Liability account
			amt = flt(r.debit) - flt(r.credit)
			if amt <= 0:
				continue
			tag = _classify_tax_bucket(f"{r.account_name} {r.remark}", "Liability")
			if tag in buckets:
				buckets[tag]["amount"] += amt
				buckets[tag]["count"] += 1
				if len(buckets[tag]["items"]) < 30:
					buckets[tag]["items"].append({
						"date": str(r.posting_date),
						"voucher": r.voucher,
						"account": r.account_name,
						"remark": r.remark[:80],
						"amount": round(amt, 2),
					})
		elif r.root_type == "Expense":
			amt = flt(r.debit) - flt(r.credit)
			if amt == 0:
				continue
			total_expense += amt
			exp_by_acct[r.account_name] = exp_by_acct.get(r.account_name, 0.0) + amt
			tag = _classify_tax_bucket(f"{r.account_name} {r.remark}", "Expense")
			if tag == "MUNICIPAL_TAX":
				municipal_tax += amt
			elif tag in buckets:
				buckets[tag]["amount"] += amt
				buckets[tag]["count"] += 1
				if len(buckets[tag]["items"]) < 30:
					buckets[tag]["items"].append({
						"date": str(r.posting_date),
						"voucher": r.voucher,
						"account": r.account_name,
						"remark": r.remark[:80],
						"amount": round(amt, 2),
					})
		elif r.root_type == "Asset":
			# Only count tax-deductible Asset investments (e.g., PPF/ELSS/FD/NPS debits);
			# never mix Asset legs (like Bank/Cash credits) into Expense totals.
			amt = flt(r.debit) - flt(r.credit)
			if amt <= 0:
				continue
			tag = _classify_tax_bucket(f"{r.account_name} {r.remark}", "Asset")
			if tag in buckets:
				buckets[tag]["amount"] += amt
				buckets[tag]["count"] += 1
				if len(buckets[tag]["items"]) < 30:
					buckets[tag]["items"].append({
						"date": str(r.posting_date),
						"voucher": r.voucher,
						"account": r.account_name,
						"remark": r.remark[:80],
						"amount": round(amt, 2),
					})

	# Section 24(a) rental property computation
	nav = max(0.0, round(rent_income - municipal_tax, 2))
	std_ded_24a = round(nav * 0.30, 2)
	home_loan_24b = min(200000.0, round(buckets["24(b)"]["amount"], 2))
	taxable_rent = round(nav - std_ded_24a - home_loan_24b, 2)

	sections = []
	total_deductions_claimed = 0.0
	for code, _label, cap, _pats in _TAX_RULES:
		b = buckets[code]
		amt = round(b["amount"], 2)
		eligible = round(min(amt, cap), 2) if cap > 0 else amt
		headroom = round(max(0.0, cap - amt), 2) if cap > 0 else 0.0
		if code != "24(b)":
			total_deductions_claimed += eligible
		sections.append({
			"code": code,
			"label": b["label"],
			"cap": cap,
			"amount": amt,
			"eligible": eligible,
			"headroom": headroom,
			"count": b["count"],
			"items": b["items"],
		})

	est_24b_from_loans = 0.0
	try:
		from family_erp.api.tier2 import get_loans
		prev_fd_co_ln = frappe.form_dict.get("company")
		try:
			if company:
				frappe.form_dict["company"] = company
			est_24b_from_loans = flt((get_loans() or {}).get("est_annual_24b_interest", 0))
		finally:
			if prev_fd_co_ln is None:
				frappe.form_dict.pop("company", None)
			else:
				frappe.form_dict["company"] = prev_fd_co_ln
	except Exception:
		est_24b_from_loans = 0.0

	return {
		"ok": True,
		"company": company,
		"fy": fy_label,
		"fy_options": fy_options,
		"start_date": start_dt,
		"end_date": end_dt,
		"total_income": round(total_income, 2),
		"total_expense": round(total_expense, 2),
		"net_surplus": round(total_income - total_expense, 2),
		"rental_24a": {
			"gross_rent": round(rent_income, 2),
			"municipal_tax": round(municipal_tax, 2),
			"nav": nav,
			"std_deduction_30pct": std_ded_24a,
			"home_loan_interest_24b": home_loan_24b,
			"est_annual_24b_from_loans": round(est_24b_from_loans, 2),
			"net_taxable_rent": taxable_rent,
		},
		"interest_income_80tta": round(interest_income, 2),
		"sections": sections,
		"total_deductions_eligible": round(total_deductions_claimed, 2),
		"income_by_account": sorted(
			[{"account": k, "amount": round(v, 2)} for k, v in inc_by_acct.items()],
			key=lambda x: -x["amount"],
		),
		"expense_by_account": sorted(
			[{"account": k, "amount": round(v, 2)} for k, v in exp_by_acct.items()],
			key=lambda x: -x["amount"],
		),
	}


def _rows_to_csv_bytes(headers, rows):
	from family_erp.api.tools import _safe_csv_cell

	buf = io.StringIO()
	writer = csv.writer(buf)
	writer.writerow([_safe_csv_cell(h) for h in headers])
	for r in rows:
		writer.writerow([_safe_csv_cell(c) for c in r])
	return buf.getvalue().encode("utf-8-sig")


@frappe.whitelist()
def download_ca_export_zip(fy=None):
	"""Build and download a single ZIP bundle containing FY Transactions, I&E, Balance Sheet, Rent Ledger & Tax Schedule CSVs."""
	company, _can_write = _resolve_portal_company()
	fy_label, start_dt, end_dt = _parse_fy(fy)
	pack = get_indian_tax_pack(fy_label)
	slug = f"{company.replace(' ', '_')}_{fy_label.replace(' ', '_')}"

	# 1. Transactions (from GL Entry so Sales Invoice rent & Payment Entry records reconcile with Balance Sheet)
	tx_rows = frappe.db.sql(
		"""SELECT gle.posting_date, gle.voucher_no, gle.voucher_type,
		          COALESCE(je.cheque_no, '') AS cheque_no,
		          gle.account, gle.debit, gle.credit,
		          COALESCE(NULLIF(je.user_remark, ''), gle.remarks, '') AS remark
		   FROM `tabGL Entry` gle
		   LEFT JOIN `tabJournal Entry` je
		     ON gle.voucher_type = 'Journal Entry' AND je.name = gle.voucher_no
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND gle.posting_date BETWEEN %s AND %s
		   ORDER BY gle.posting_date ASC, gle.voucher_no ASC""",
		(company, start_dt, end_dt),
		as_list=True,
	)

	# 2. Income & Expense summary
	ie_rows = [["Income", x["account"], x["amount"]] for x in pack["income_by_account"]]
	ie_rows += [["Expense", x["account"], x["amount"]] for x in pack["expense_by_account"]]
	ie_rows.append(["SUMMARY", "Total Income", pack["total_income"]])
	ie_rows.append(["SUMMARY", "Total Expense", pack["total_expense"]])
	ie_rows.append(["SUMMARY", "Net Surplus / (Deficit)", pack["net_surplus"]])

	# 3. Balance Sheet as of FY end
	bs_rows = frappe.db.sql(
		"""SELECT acc.root_type, acc.account_type, acc.name,
		          ROUND(COALESCE(SUM(gle.debit - gle.credit), 0), 2) AS net_dr_cr
		   FROM `tabGL Entry` gle
		   INNER JOIN `tabAccount` acc ON acc.name = gle.account
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND gle.posting_date <= %s
		     AND acc.root_type IN ('Asset', 'Liability', 'Equity')
		   GROUP BY acc.root_type, acc.account_type, acc.name
		   HAVING ABS(net_dr_cr) > 0.005
		   ORDER BY acc.root_type, acc.name""",
		(company, end_dt),
		as_list=True,
	)

	# 4. Rent Ledger (always scoped to the requested company to prevent cross-company leaks in CA export)
	bill_filters = {"posting_date": ["between", [start_dt, end_dt]], "docstatus": ["!=", 2], "owner_company": company}
	bills = frappe.get_list(
		"Tenant Monthly Bill",
		filters=bill_filters,
		fields=["posting_date", "billing_month", "owner_company", "property", "tenant", "rent_amount", "eb_amount", "water_amount", "other_charges", "total_amount", "sales_invoice", "docstatus"],
		order_by="posting_date asc",
		limit_page_length=5000,
	)
	rent_rows = [
		[b.posting_date, b.billing_month, b.owner_company, b.property, b.tenant, b.rent_amount, b.eb_amount, b.water_amount, b.other_charges, b.total_amount, b.sales_invoice or "", "Submitted" if b.docstatus == 1 else "Draft"]
		for b in bills
	]

	# 5. Tax Schedule
	tax_rows = [
		["24(a)", "Gross Rental Income", "", pack["rental_24a"]["gross_rent"], ""],
		["24(a)", "Less: Municipal / Property Taxes", "", pack["rental_24a"]["municipal_tax"], ""],
		["24(a)", "Net Annual Value (NAV)", "", pack["rental_24a"]["nav"], ""],
		["24(a)", "Less: 30% Standard Deduction", "", pack["rental_24a"]["std_deduction_30pct"], ""],
		["24(b)", "Less: Home Loan Interest", 200000.0, pack["rental_24a"]["home_loan_interest_24b"], ""],
		["24(a)", "Net Taxable Rental Income", "", pack["rental_24a"]["net_taxable_rent"], ""],
		["80TTA", "Savings Account Interest Income", "", pack["interest_income_80tta"], ""],
	]
	for s in pack["sections"]:
		tax_rows.append([s["code"], s["label"], s["cap"] or "No cap", s["amount"], s["eligible"]])

	zbuf = io.BytesIO()
	with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
		zf.writestr(f"01_transactions_{slug}.csv", _rows_to_csv_bytes(["Date", "Voucher", "Type", "Ref/Cheque", "Account", "Debit", "Credit", "Remark"], tx_rows))
		zf.writestr(f"02_income_expense_{slug}.csv", _rows_to_csv_bytes(["Group", "Account", "Amount"], ie_rows))
		zf.writestr(f"03_balance_sheet_{slug}.csv", _rows_to_csv_bytes(["Root Type", "Account Type", "Account", "Net Dr-Cr"], bs_rows))
		zf.writestr(f"04_rent_ledger_{slug}.csv", _rows_to_csv_bytes(["Date", "Month", "Owner", "Property", "Tenant", "Rent", "EB", "Water", "Other", "Total", "Sales Invoice", "Status"], rent_rows))
		zf.writestr(f"05_tax_schedule_{slug}.csv", _rows_to_csv_bytes(["Section", "Description", "Cap", "Recorded Amount", "Eligible"], tax_rows))

	frappe.local.response.filename = f"CA_Export_{slug}.zip"
	frappe.local.response.filecontent = zbuf.getvalue()
	frappe.local.response.type = "download"


# ---------- Manual Asset / Investment Holdings (Zero-Migration Storage in DefaultValue) ----------
def _holdings_key(company):
	return f"family_holdings::{company}"


def _read_holdings(company):
	raw = frappe.db.get_default(_holdings_key(company)) or "[]"
	try:
		items = json.loads(raw)
		return items if isinstance(items, list) else []
	except Exception:
		return []


def _write_holdings(company, items):
	frappe.db.set_default(_holdings_key(company), json.dumps(items))


@frappe.whitelist()
def get_manual_holdings():
	"""Return manual asset/investment holdings combined with ledger Net Worth for the locked company."""
	company, can_write = _resolve_portal_company()
	holdings = _read_holdings(company)

	# Compute ledger Assets - Liabilities
	gl = frappe.db.sql(
		"""SELECT acc.root_type, COALESCE(SUM(gle.debit - gle.credit), 0) AS net
		   FROM `tabGL Entry` gle
		   INNER JOIN `tabAccount` acc ON acc.name = gle.account
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND acc.root_type IN ('Asset', 'Liability')
		   GROUP BY acc.root_type""",
		(company,),
		as_dict=True,
	)
	assets = 0.0
	liabilities = 0.0
	for r in gl:
		if r.root_type == "Asset":
			assets += flt(r.net)
		elif r.root_type == "Liability":
			liabilities += -flt(r.net)
	ledger_net_worth = round(assets - liabilities, 2)

	by_class = {}
	total_value = 0.0
	linked_value = 0.0
	unlinked_value = 0.0
	total_cost = 0.0
	cost_known_value = 0.0
	cost_known_count = 0
	for h in holdings:
		val = flt(h.get("current_value"))
		cost = flt(h.get("cost_basis"))
		cls = h.get("asset_class") or "Other"
		total_value += val
		if (h.get("linked_account") or "").strip():
			linked_value += val
		else:
			unlinked_value += val
		if cost > 0:
			total_cost += cost
			cost_known_value += val
			cost_known_count += 1
		by_class[cls] = round(by_class.get(cls, 0.0) + val, 2)

	unrealized_gain = round(cost_known_value - total_cost, 2) if cost_known_count > 0 else 0.0

	return {
		"ok": True,
		"can_write": can_write,
		"company": company,
		"holdings": sorted(holdings, key=lambda x: -flt(x.get("current_value"))),
		"total_value": round(total_value, 2),
		"linked_value": round(linked_value, 2),
		"unlinked_value": round(unlinked_value, 2),
		"total_cost": round(total_cost, 2),
		"cost_known_count": cost_known_count,
		"unrealized_gain": unrealized_gain,
		"allocation": sorted(
			[{"asset_class": k, "value": v} for k, v in by_class.items()],
			key=lambda x: -x["value"],
		),
		"ledger_assets": round(assets, 2),
		"ledger_liabilities": round(liabilities, 2),
		"ledger_net_worth": ledger_net_worth,
		# Exclude holdings tied to an active ledger account to prevent double-counting
		"combined_net_worth": round(ledger_net_worth + unlinked_value, 2),
	}


@frappe.whitelist(methods=["POST"])
def save_manual_holding(holding_json):
	"""Create or update a manual asset/investment holding (FD, MF, Stocks, Gold, Real Estate, PPF, NPS)."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	data = json.loads(holding_json) if isinstance(holding_json, str) else (holding_json or {})
	name = str(data.get("name") or "").strip()
	if not name:
		frappe.throw(_("Holding Name is required."))
	cur_val = round(flt(data.get("current_value")), 2)
	cost = round(flt(data.get("cost_basis")), 2)
	if cur_val < 0 or cost < 0:
		frappe.throw(_("Values cannot be negative."))

	linked_acct = str(data.get("linked_account") or "").strip()[:140]
	if linked_acct:
		la_meta = frappe.db.get_value("Account", linked_acct, ["company", "is_group"], as_dict=True)
		if not la_meta or la_meta.company != company or cint(la_meta.is_group):
			frappe.throw(_("Linked Account must be a valid leaf account in your company."), frappe.ValidationError)

	hid = str(data.get("id") or "").strip() or uuid.uuid4().hex[:10]
	entry = {
		"id": hid,
		"name": name[:80],
		"asset_class": str(data.get("asset_class") or "Mutual Fund")[:40],
		"holder": str(data.get("holder") or "").strip()[:60],
		"institution": str(data.get("institution") or "")[:60],
		"cost_basis": cost,
		"current_value": cur_val,
		"updated_on": str(data.get("updated_on") or today()),
		"notes": str(data.get("notes") or "")[:200],
		"scheme_code": str(data.get("scheme_code") or "")[:20],
		"ticker": str(data.get("ticker") or "").strip().upper()[:24],
		"linked_account": linked_acct,
		"isin": str(data.get("isin") or "").strip().upper()[:20],
		"last_nav": round(max(0.0, flt(data.get("last_nav"))), 4) if data.get("last_nav") not in (None, "") else 0.0,
		"units": round(max(0.0, flt(data.get("units"))), 4),
		"perf_exclude_reason": str(data.get("perf_exclude_reason") or "").strip()[:140],
	}
	def _updater(cur):
		items = cur if isinstance(cur, list) else []
		for i, existing in enumerate(items):
			if existing.get("id") == hid:
				items[i] = entry
				return items
		items.append(entry)
		return items

	_locked_update_default_json(_holdings_key(company), _updater, default=[])
	return {"ok": True, "holding": entry}


@frappe.whitelist(methods=["POST"])
def delete_manual_holding(holding_id):
	"""Delete a manual asset/investment holding from the locked company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	hid = str(holding_id or "").strip()
	_locked_update_default_json(
		_holdings_key(company),
		lambda cur: [x for x in (cur if isinstance(cur, list) else []) if x.get("id") != hid],
		default=[],
	)
	return {"ok": True}
