# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Tier-2 bundle APIs: Household Consolidated All-Family View, Loan/EMI Amortization & Prepay Tracker, Live MF NAV (mfapi.in), and Multi-Currency FX Rates."""

import json
import math
import urllib.parse
import urllib.request
import uuid

import frappe
from frappe import _
from frappe.utils import flt, getdate, today

from family_erp.api.portal_common import resolve_portal_company as _resolve_portal_company
from family_erp.setup.permissions import has_cross_company_property_access


# ---------- 1. Household Consolidated View ("All Family" Mode, read-only) ----------
@frappe.whitelist()
def get_consolidated_family_overview():
	"""Return read-only consolidated KPIs across all accessible family companies."""
	portal_company, _can_write = _resolve_portal_company()
	can_multi = has_cross_company_property_access()

	if can_multi:
		companies = frappe.get_all("Company", pluck="name", order_by="name asc", ignore_permissions=True)
	else:
		companies = [portal_company] if portal_company else []

	cur_month = str(today())[:7]
	m_start = f"{cur_month}-01"
	t = getdate(today())
	fy_start_yr = t.year if t.month >= 4 else t.year - 1
	fy_start = f"{fy_start_yr}-04-01"

	rows = []
	totals = {
		"liquid_cash": 0.0,
		"cc_owed": 0.0,
		"ledger_nw": 0.0,
		"holdings_val": 0.0,
		"combined_nw": 0.0,
		"month_income": 0.0,
		"month_expense": 0.0,
		"fy_rent": 0.0,
	}

	for comp in companies:
		gl_nw = frappe.db.sql(
			"""SELECT acc.root_type, COALESCE(SUM(gle.debit - gle.credit), 0) AS net
			   FROM `tabGL Entry` gle
			   INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company = %s AND gle.is_cancelled = 0
			     AND acc.root_type IN ('Asset', 'Liability')
			   GROUP BY acc.root_type""",
			(comp,),
			as_dict=True,
		)
		assets = sum(flt(r.net) for r in gl_nw if r.root_type == "Asset")
		liabs = sum(-flt(r.net) for r in gl_nw if r.root_type == "Liability")
		ledger_nw = round(assets - liabs, 2)

		liq = frappe.db.sql(
			"""SELECT COALESCE(SUM(gle.debit - gle.credit), 0) AS bal
			   FROM `tabGL Entry` gle
			   INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company = %s AND gle.is_cancelled = 0
			     AND acc.account_type IN ('Bank', 'Cash') AND acc.is_group = 0""",
			(comp,),
			as_dict=True,
		)
		liquid_cash = round(flt(liq[0].bal if liq else 0), 2)

		cc_rows = frappe.db.sql(
			"""SELECT acc.name, COALESCE(SUM(gle.credit - gle.debit), 0) AS owed
			   FROM `tabGL Entry` gle
			   INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company = %s AND gle.is_cancelled = 0 AND acc.is_group = 0
			     AND (acc.account_type = 'Credit Card'
			       OR (acc.root_type = 'Liability' AND (
			         LOWER(acc.account_name) LIKE '%%credit card%%'
			         OR LOWER(acc.account_name) LIKE '%%card%%'
			         OR LOWER(COALESCE(acc.parent_account, '')) LIKE '%%credit card%%'
			       )))
			   GROUP BY acc.name""",
			(comp,),
			as_dict=True,
		)
		cc_owed = round(sum(max(0.0, flt(r.owed)) for r in cc_rows), 2)

		ie = frappe.db.sql(
			"""SELECT acc.root_type,
			          SUM(gle.credit - gle.debit) AS cr_net,
			          SUM(gle.debit - gle.credit) AS dr_net
			   FROM `tabGL Entry` gle
			   INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company = %s AND gle.is_cancelled = 0
			     AND gle.posting_date >= %s
			     AND acc.root_type IN ('Income', 'Expense')
			   GROUP BY acc.root_type""",
			(comp, m_start),
			as_dict=True,
		)
		m_inc = round(sum(flt(r.cr_net) for r in ie if r.root_type == "Income"), 2)
		m_exp = round(sum(flt(r.dr_net) for r in ie if r.root_type == "Expense"), 2)

		# Manual holdings stored in DefaultValue
		holdings_raw = frappe.db.get_default(f"family_holdings::{comp}") or "[]"
		try:
			h_items = json.loads(holdings_raw)
			holdings_val = round(sum(flt(x.get("current_value")) for x in h_items if isinstance(x, dict)), 2)
		except Exception:
			holdings_val = 0.0

		rent_raw = frappe.db.sql(
			"""SELECT COALESCE(SUM(rent_amount), 0) AS tot
			   FROM `tabTenant Monthly Bill`
			   WHERE owner_company = %s AND docstatus = 1 AND posting_date >= %s""",
			(comp, fy_start),
			as_dict=True,
		)
		fy_rent = round(flt(rent_raw[0].tot if rent_raw else 0), 2)

		comb_nw = round(ledger_nw + holdings_val, 2)
		row = {
			"company": comp,
			"is_primary": comp == portal_company,
			"liquid_cash": liquid_cash,
			"cc_owed": cc_owed,
			"ledger_nw": ledger_nw,
			"holdings_val": holdings_val,
			"combined_nw": comb_nw,
			"month_income": m_inc,
			"month_expense": m_exp,
			"fy_rent": fy_rent,
		}
		rows.append(row)
		for k in totals:
			totals[k] = round(totals[k] + row[k], 2)

	return {
		"ok": True,
		"can_multi": can_multi,
		"month": cur_month,
		"fy_start": fy_start,
		"companies": rows,
		"totals": totals,
	}


# ---------- 2. Loan / EMI Amortization & Prepayment Tracker ----------
def _loans_key(company):
	return f"family_loans::{company}"


def _read_loans(company):
	raw = frappe.db.get_default(_loans_key(company)) or "[]"
	try:
		items = json.loads(raw)
		return items if isinstance(items, list) else []
	except Exception:
		return []


def _write_loans(company, items):
	frappe.db.set_default(_loans_key(company), json.dumps(items))


def _calc_emi_metrics(principal, annual_rate_pct, emi_override, remaining_months):
	p = max(0.0, flt(principal))
	r = max(0.0, flt(annual_rate_pct)) / 1200.0
	n = max(1, int(flt(remaining_months) or 1))
	if emi_override and flt(emi_override) > 0:
		emi = flt(emi_override)
	elif r > 0:
		factor = (1 + r) ** n
		emi = p * r * factor / (factor - 1)
	else:
		emi = p / n

	# Compute exact amortization totals & remaining months
	bal = p
	tot_int = 0.0
	months = 0
	first_int = round(bal * r, 2) if bal > 0 else 0.0
	first_prin = round(max(0.0, emi - first_int), 2)
	while bal > 0.5 and months < 600:
		interest = bal * r
		prin = emi - interest
		if prin <= 0:
			months = 600
			tot_int = 0.0
			break
		if prin >= bal:
			tot_int += interest
			bal = 0.0
			months += 1
			break
		bal -= prin
		tot_int += interest
		months += 1

	return {
		"emi": round(emi, 2),
		"months_left": months,
		"total_interest_left": round(tot_int, 2),
		"next_interest": first_int,
		"next_principal": first_prin,
	}


def _read_loan_stmt_meta(company):
	raw = frappe.db.get_default(f"family_loan_stmt_meta::{company}") or "{}"
	try:
		data = json.loads(raw)
		return data if isinstance(data, dict) else {}
	except Exception:
		return {}


def _attach_stmt_meta(item, meta, live_bal):
	if not meta or not isinstance(meta, dict):
		return item
	stmt_out = flt(meta.get("outstanding_amount"), 2)
	item["stmt_as_on_date"] = meta.get("as_on_date") or ""
	item["stmt_account_no"] = meta.get("account_no") or ""
	item["stmt_outstanding"] = stmt_out
	item["stmt_gl_diff"] = round(stmt_out - flt(live_bal, 2), 2) if (stmt_out > 0 and live_bal is not None) else 0.0
	item["stmt_sanctioned_amount"] = flt(meta.get("sanctioned_amount"), 2)
	item["stmt_bank_emi"] = flt(meta.get("bank_emi"), 2)
	item["stmt_loan_term_months"] = int(meta.get("loan_term_months") or 0)
	item["stmt_remaining_tenure"] = int(meta.get("remaining_tenure_months") or 0)
	item["stmt_open_date"] = meta.get("open_date") or ""
	item["stmt_ifsc"] = meta.get("ifsc") or ""
	item["stmt_branch_email"] = meta.get("branch_email") or ""
	item["stmt_rate_changes"] = meta.get("rate_changes") or []
	return item


def _load_enriched_loans(company):
	"""Return enriched loans (saved + auto-detected) with live balance, recurring EMI, and implied rate."""
	loans = _read_loans(company)
	stmt_meta_map = _read_loan_stmt_meta(company)

	# Fetch selectable Liability accounts & Recurring Rules for linking
	liability_accounts = frappe.db.sql(
		"""
		SELECT name, account_name
		FROM `tabAccount`
		WHERE company = %(company)s
			AND is_group = 0
			AND disabled = 0
			AND root_type = 'Liability'
		ORDER BY account_name ASC
		""",
		{"company": company},
		as_dict=True,
	)
	recurring_rules = []
	rec_map = {}
	rec_by_account = {}
	if frappe.db.table_exists("Family Recurring Rule"):
		recurring_rules = frappe.get_all(
			"Family Recurring Rule",
			filters={"company": company, "is_active": 1},
			fields=["name", "rule_name", "amount", "next_run_date", "from_account", "to_account"],
			order_by="rule_name asc",
		)
		rec_map = {r.name: r for r in recurring_rules}
		for r in recurring_rules:
			if r.to_account:
				rec_by_account.setdefault(r.to_account, r)
			if r.from_account:
				rec_by_account.setdefault(r.from_account, r)

	# Batch-fetch live GL balances & statement interest history for linked + auto-detected Loan accounts
	saved_linked = {(ln.get("liability_account") or "").strip() for ln in loans if (ln.get("liability_account") or "").strip()}
	auto_loan_accts = [
		a for a in liability_accounts
		if "loan" in (a.account_name or "").lower() and a.name not in saved_linked
	]
	all_fetch_accts = sorted(saved_linked | {a.name for a in auto_loan_accts})
	gl_bal_map = {}
	int_info_map = {}
	if all_fetch_accts:
		import calendar
		from frappe.utils import getdate, today as _today
		t_date = getdate(_today())
		fy_start_yr = t_date.year if t_date.month >= 4 else (t_date.year - 1)
		fy_start = f"{fy_start_yr}-04-01"

		bal_rows = frappe.db.sql(
			"""
			SELECT account, ROUND(COALESCE(SUM(credit - debit), 0), 2) AS bal
			FROM `tabGL Entry`
			WHERE company = %(company)s
				AND is_cancelled = 0
				AND account IN %(accounts)s
			GROUP BY account
			""",
			{"company": company, "accounts": tuple(all_fetch_accts)},
			as_dict=True,
		)
		gl_bal_map = {r.account: flt(r.bal, 2) for r in bal_rows}

		int_rows = frappe.db.sql(
			"""
			SELECT account, posting_date, ROUND(credit, 2) AS amt
			FROM `tabGL Entry`
			WHERE company = %(company)s
				AND is_cancelled = 0
				AND account IN %(accounts)s
				AND credit > 0
				AND (LOWER(IFNULL(against, '')) LIKE '%%interest%%' OR LOWER(IFNULL(remarks, '')) LIKE '%%interest%%')
			ORDER BY posting_date DESC, creation DESC
			""",
			{"company": company, "accounts": tuple(all_fetch_accts)},
			as_dict=True,
		)
		for r in int_rows:
			info = int_info_map.setdefault(r.account, {
				"last_amount": 0.0,
				"last_date": "",
				"fy_paid": 0.0,
				"implied_rate": 0.0,
			})
			pdate_str = str(r.posting_date)
			if not info["last_date"]:
				info["last_amount"] = flt(r.amt, 2)
				info["last_date"] = pdate_str
			if pdate_str >= fy_start:
				info["fy_paid"] = round(info["fy_paid"] + flt(r.amt, 2), 2)

		# Estimate annualized interest rate from latest posted monthly interest & balance as of that date
		for acct, info in int_info_map.items():
			if info["last_amount"] > 0 and info["last_date"]:
				d_obj = getdate(info["last_date"])
				days_in_mo = calendar.monthrange(d_obj.year, d_obj.month)[1]
				bal_at_row = frappe.db.sql(
					"""
					SELECT COALESCE(SUM(credit - debit), 0) AS bal
					FROM `tabGL Entry`
					WHERE company = %(company)s
						AND is_cancelled = 0
						AND account = %(account)s
						AND posting_date <= %(pdate)s
					""",
					{"company": company, "account": acct, "pdate": info["last_date"]},
					as_dict=True,
				)
				bal_val = flt(bal_at_row[0].bal) if bal_at_row else 0.0
				if bal_val > 0 and days_in_mo > 0:
					info["implied_rate"] = round((info["last_amount"] / bal_val) * (365.0 / days_in_mo) * 100.0, 2)

	enriched = []
	total_bal = 0.0
	total_emi = 0.0
	est_24b = 0.0
	total_fy_int = 0.0
	for ln in loans:
		liab_acct = (ln.get("liability_account") or "").strip()
		rec_id = (ln.get("recurring_rule") or "").strip()
		has_live = bool(liab_acct and liab_acct in gl_bal_map)
		live_bal = flt(gl_bal_map.get(liab_acct, 0.0), 2) if has_live else None
		effective_principal = live_bal if (has_live and live_bal > 0) else flt(ln.get("principal"))
		rec_info = rec_map.get(rec_id) or (rec_by_account.get(liab_acct) if liab_acct else None)
		int_info = int_info_map.get(liab_acct, {}) if liab_acct else {}
		stmt_meta = stmt_meta_map.get(liab_acct) if liab_acct else None
		stmt_roi = flt((stmt_meta or {}).get("annual_rate"))
		rate_val = flt(ln.get("annual_rate")) or stmt_roi or flt(int_info.get("implied_rate"))
		rate_source = (
			"manual" if flt(ln.get("annual_rate")) > 0
			else ("stmt_official" if stmt_roi > 0 else ("stmt_implied" if flt(int_info.get("implied_rate")) > 0 else ""))
		)
		rate_from_stmt = rate_source in ("stmt_official", "stmt_implied")
		emi_input = flt(ln.get("emi")) or (flt(rec_info.amount) if rec_info and flt(rec_info.amount) > 0 else 0)
		m = _calc_emi_metrics(effective_principal, rate_val, emi_input, ln.get("remaining_months"))
		item = {
			**ln,
			**m,
			"principal": effective_principal,
			"annual_rate": rate_val,
			"rate_from_stmt": rate_from_stmt,
			"rate_source": rate_source,
			"last_interest_amount": flt(int_info.get("last_amount", 0.0), 2),
			"last_interest_date": int_info.get("last_date", ""),
			"fy_interest_paid": flt(int_info.get("fy_paid", 0.0), 2),
			"has_live_balance": has_live and live_bal > 0,
			"live_balance": live_bal,
			"is_auto": False,
			"recurring_rule": rec_id or (rec_info.name if rec_info else ""),
			"recurring_rule_name": rec_info.rule_name if rec_info else "",
			"recurring_amount": flt(rec_info.amount, 2) if rec_info else 0.0,
			"next_emi_date": str(rec_info.next_run_date) if (rec_info and rec_info.next_run_date) else "",
		}
		_attach_stmt_meta(item, stmt_meta, live_bal)
		enriched.append(item)
		total_bal += effective_principal
		total_emi += m["emi"]
		total_fy_int += item["fy_interest_paid"]
		if (ln.get("loan_type") or "").lower() == "home loan":
			est_24b += m["next_interest"] * min(12, m["months_left"])

	# Auto-include unlinked Loan Liability accounts with a balance or matched EMI rule
	for a in auto_loan_accts:
		bal = flt(gl_bal_map.get(a.name, 0.0), 2)
		rec_info = rec_by_account.get(a.name)
		int_info = int_info_map.get(a.name, {})
		if abs(bal) < 0.01 and not rec_info:
			continue
		aname_low = (a.account_name or "").lower()
		if "home" in aname_low:
			ltype = "Home Loan"
		elif "educat" in aname_low:
			ltype = "Education Loan"
		elif "car" in aname_low or "vehicle" in aname_low:
			ltype = "Car Loan"
		elif "gold" in aname_low:
			ltype = "Gold Loan"
		else:
			ltype = "Other"
		emi_val = flt(rec_info.amount, 2) if rec_info else 0.0
		stmt_meta = stmt_meta_map.get(a.name)
		stmt_roi = flt((stmt_meta or {}).get("annual_rate"))
		implied_rate = flt(int_info.get("implied_rate", 0.0))
		effective_rate = stmt_roi if stmt_roi > 0 else implied_rate
		rate_source = "stmt_official" if stmt_roi > 0 else ("stmt_implied" if implied_rate > 0 else "")
		rem_guess = int((stmt_meta or {}).get("remaining_tenure_months") or 0) or 120
		effective_prin = bal if bal > 0 else 0.0
		if effective_prin > 0 and emi_val > 0 and effective_rate > 0:
			m = _calc_emi_metrics(effective_prin, effective_rate, emi_val, rem_guess)
		elif effective_prin > 0 and emi_val > 0:
			m = _calc_emi_metrics(effective_prin, 8.5, emi_val, rem_guess)
		else:
			m = {
				"emi": emi_val,
				"months_left": 0,
				"total_interest_left": 0.0,
				"next_interest": flt(int_info.get("last_amount", 0.0), 2),
				"next_principal": 0.0,
			}
		fy_int = flt(int_info.get("fy_paid", 0.0), 2)
		total_fy_int += fy_int
		if ltype == "Home Loan" and m["next_interest"] > 0:
			est_24b += m["next_interest"] * min(12, m["months_left"] or 12)
		auto_item = {
			"id": "",
			"auto_key": a.name,
			"name": a.account_name,
			"loan_type": ltype,
			"lender": "",
			"principal": bal,
			"annual_rate": effective_rate,
			"rate_from_stmt": effective_rate > 0,
			"rate_source": rate_source,
			"last_interest_amount": flt(int_info.get("last_amount", 0.0), 2),
			"last_interest_date": int_info.get("last_date", ""),
			"fy_interest_paid": fy_int,
			"remaining_months": m["months_left"],
			"emi": m["emi"],
			"total_interest_left": m["total_interest_left"],
			"next_interest": m["next_interest"],
			"next_principal": m["next_principal"],
			"months_left": m["months_left"],
			"liability_account": a.name,
			"has_live_balance": True,
			"live_balance": bal,
			"is_auto": True,
			"recurring_rule": rec_info.name if rec_info else "",
			"recurring_rule_name": rec_info.rule_name if rec_info else "",
			"recurring_amount": flt(rec_info.amount, 2) if rec_info else 0.0,
			"next_emi_date": str(rec_info.next_run_date) if (rec_info and rec_info.next_run_date) else "",
		}
		_attach_stmt_meta(auto_item, stmt_meta, bal)
		enriched.append(auto_item)
		if bal > 0:
			total_bal += bal
		total_emi += m["emi"]
	return {
		"loans": enriched,
		"liability_accounts": liability_accounts,
		"recurring_rules": recurring_rules,
		"total_bal": total_bal,
		"total_emi": total_emi,
		"est_24b": est_24b,
		"total_fy_int": total_fy_int,
	}


@frappe.whitelist()
def get_loans():
	"""Return saved loans with live EMI amortization metrics, linked ledger balance, and linked recurring EMI info."""
	company, can_write = _resolve_portal_company()
	ctx = _load_enriched_loans(company)
	return {
		"ok": True,
		"can_write": can_write,
		"loans": ctx["loans"],
		"liability_accounts": ctx["liability_accounts"],
		"recurring_rules": [
			{
				"name": r.name,
				"rule_name": r.rule_name,
				"amount": flt(r.amount, 2),
				"next_run_date": str(r.next_run_date) if r.next_run_date else "",
			}
			for r in ctx["recurring_rules"]
		],
		"total_balance": round(ctx["total_bal"], 2),
		"total_monthly_emi": round(ctx["total_emi"], 2),
		"est_annual_24b_interest": round(ctx["est_24b"], 2),
		"total_fy_interest": round(ctx["total_fy_int"], 2),
	}


@frappe.whitelist(methods=["POST"])
def save_loan(loan_json):
	"""Create or update a loan record in DefaultValue."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	data = json.loads(loan_json) if isinstance(loan_json, str) else (loan_json or {})
	name = str(data.get("name") or "").strip()
	if not name:
		frappe.throw(_("Loan Name is required."))
	lid = str(data.get("id") or "").strip() or uuid.uuid4().hex[:10]
	entry = {
		"id": lid,
		"name": name[:80],
		"loan_type": str(data.get("loan_type") or "Home Loan")[:40],
		"lender": str(data.get("lender") or "")[:60],
		"principal": round(max(0.0, flt(data.get("principal"))), 2),
		"annual_rate": round(max(0.0, flt(data.get("annual_rate"))), 3),
		"remaining_months": max(1, int(flt(data.get("remaining_months") or 12))),
		"emi": round(max(0.0, flt(data.get("emi"))), 2),
		"liability_account": str(data.get("liability_account") or "").strip(),
		"recurring_rule": str(data.get("recurring_rule") or "").strip(),
	}
	items = _read_loans(company)
	replaced = False
	for i, ex in enumerate(items):
		if ex.get("id") == lid:
			items[i] = entry
			replaced = True
			break
	if not replaced:
		items.append(entry)
	_write_loans(company, items)
	return {"ok": True, "loan": entry}


@frappe.whitelist(methods=["POST"])
def delete_loan(loan_id):
	"""Delete a saved loan."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	items = [x for x in _read_loans(company) if x.get("id") != str(loan_id or "").strip()]
	_write_loans(company, items)
	return {"ok": True}


@frappe.whitelist()
def simulate_loan_prepayment(loan_id, prepay_amount):
	"""Calculate interest saved and months cut from a one-time principal prepayment."""
	company, _can_write = _resolve_portal_company()
	target_id = str(loan_id or "").strip()
	enriched = _load_enriched_loans(company)["loans"]
	ln = next(
		(x for x in enriched if (x.get("id") and x.get("id") == target_id) or (x.get("auto_key") and x.get("auto_key") == target_id)),
		None,
	)
	if not ln:
		frappe.throw(_("Loan not found."), frappe.DoesNotExistError)
	prepay = max(0.0, flt(prepay_amount))
	principal = flt(ln.get("principal"))
	annual_rate = flt(ln.get("annual_rate"))
	emi_val = flt(ln.get("emi"))
	rem_months = int(flt(ln.get("remaining_months") or ln.get("months_left") or 120))
	base = _calc_emi_metrics(principal, annual_rate, emi_val, rem_months)
	new_p = max(0.0, principal - prepay)
	after = _calc_emi_metrics(new_p, annual_rate, base["emi"], rem_months)
	return {
		"ok": True,
		"loan_name": ln.get("name"),
		"prepay_amount": round(prepay, 2),
		"base_months": base["months_left"],
		"new_months": after["months_left"],
		"months_saved": max(0, base["months_left"] - after["months_left"]),
		"base_interest": base["total_interest_left"],
		"new_interest": after["total_interest_left"],
		"interest_saved": round(max(0.0, base["total_interest_left"] - after["total_interest_left"]), 2),
	}


# ---------- 3. Auto-Fetch Live Mutual Fund NAV via AMFI (api.mfapi.in) ----------
@frappe.whitelist()
def search_mf_schemes(query):
	"""Search Indian mutual fund scheme codes via public api.mfapi.in (with offline fallback)."""
	_resolve_portal_company()
	q = str(query or "").strip()
	if len(q) < 3:
		return {"ok": True, "results": []}
	url = f"https://api.mfapi.in/mf/search?q={urllib.parse.quote(q)}"
	try:
		with urllib.request.urlopen(url, timeout=6) as resp:
			data = json.loads(resp.read().decode("utf-8"))
		results = [
			{"scheme_code": str(x.get("schemeCode")), "scheme_name": x.get("schemeName")}
			for x in (data or [])[:15]
		]
		return {"ok": True, "results": results}
	except Exception as e:
		return {"ok": False, "message": f"Could not reach api.mfapi.in: {e}", "results": []}


@frappe.whitelist(methods=["POST"])
def refresh_mf_navs():
	"""Refresh current_value of all Mutual Fund holdings that have scheme_code and units."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	key = f"family_holdings::{company}"
	raw = frappe.db.get_default(key) or "[]"
	try:
		items = json.loads(raw)
	except Exception:
		items = []

	updated = 0
	errors = []
	for h in items:
		code = str(h.get("scheme_code") or "").strip()
		units = flt(h.get("units"))
		if not code or not code.isdigit() or units <= 0:
			continue
		try:
			with urllib.request.urlopen(f"https://api.mfapi.in/mf/{urllib.parse.quote(code, safe='')}/latest", timeout=6) as resp:
				payload = json.loads(resp.read().decode("utf-8"))
			nav_rows = payload.get("data") or []
			if nav_rows:
				nav = flt(nav_rows[0].get("nav"))
				if nav > 0:
					h["last_nav"] = round(nav, 4)
					h["current_value"] = round(units * nav, 2)
					h["updated_on"] = str(today())
					updated += 1
		except Exception as e:
			errors.append(f"{h.get('name')}: {e}")

	if updated:
		frappe.db.set_default(key, json.dumps(items))
		frappe.db.commit()
	return {"ok": True, "updated": updated, "errors": errors}


# ---------- 4. Multi-Currency FX Rates & Converter ----------
_DEFAULT_FX = {"USD": 84.5, "AED": 23.0, "EUR": 91.0, "GBP": 107.0, "SGD": 63.0, "INR": 1.0}


@frappe.whitelist()
def get_fx_rates(refresh=0):
	"""Return INR exchange rates (cached in DefaultValue, optional live fetch via open.er-api.com)."""
	_company, can_write = _resolve_portal_company()
	key = "family_erp_fx_rates_inr"
	raw = frappe.db.get_default(key)
	rates = dict(_DEFAULT_FX)
	if raw:
		try:
			parsed = json.loads(raw)
			if isinstance(parsed, dict):
				rates.update({k: flt(v) for k, v in parsed.items() if flt(v) > 0})
		except Exception as exc:
			frappe.logger("family_erp").warning(f"Failed to parse FX rates JSON: {exc}")

	live_error = ""
	if int(flt(refresh)):
		if not can_write:
			frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
		try:
			with urllib.request.urlopen("https://open.er-api.com/v6/latest/INR", timeout=6) as resp:
				payload = json.loads(resp.read().decode("utf-8"))
			inr_map = payload.get("rates") or {}
			for cur in ("USD", "AED", "EUR", "GBP", "SGD"):
				val = flt(inr_map.get(cur))
				if val > 0:
					rates[cur] = round(1.0 / val, 4)
			rates["INR"] = 1.0
			frappe.db.set_default(key, json.dumps(rates))
		except Exception as e:
			live_error = str(e)

	return {"ok": True, "rates": rates, "live_error": live_error}


@frappe.whitelist(methods=["POST"])
def save_fx_rate(currency, rate):
	"""Persist a manual INR exchange rate override for a currency."""
	_company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	cur = str(currency or "").strip().upper()
	if cur not in ("USD", "AED", "EUR", "GBP", "SGD"):
		frappe.throw(_("Unsupported currency."))
	val = round(flt(rate), 4)
	if val <= 0:
		frappe.throw(_("Exchange rate must be greater than zero."))
	key = "family_erp_fx_rates_inr"
	raw = frappe.db.get_default(key)
	rates = dict(_DEFAULT_FX)
	if raw:
		try:
			parsed = json.loads(raw)
			if isinstance(parsed, dict):
				rates.update({k: flt(v) for k, v in parsed.items() if flt(v) > 0})
		except Exception as exc:
			frappe.logger("family_erp").warning(f"Failed to parse FX rates JSON: {exc}")
	rates[cur] = val
	rates["INR"] = 1.0
	frappe.db.set_default(key, json.dumps(rates))
	return {"ok": True, "currency": cur, "rate": val, "rates": rates}
