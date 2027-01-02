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
from frappe.utils import cint, flt, getdate, today

from family_erp.api.portal_common import (
	LIQUID_ACCOUNT_NOT_CLEARING_SQL,
	locked_update_default_json as _locked_update_default_json,
	resolve_portal_company as _resolve_portal_company,
	validate_account_belongs_to as _validate_account_belongs_to,
)
from family_erp.setup.permissions import has_cross_company_property_access


# ---------- 1. Household Consolidated View ("All Family" Mode, read-only) ----------
@frappe.whitelist()
def get_consolidated_family_overview():
	"""Return read-only consolidated KPIs across all accessible family companies."""
	portal_company, _can_write = _resolve_portal_company()
	user = frappe.session.user
	roles = set(frappe.get_roles(user))
	if "System Manager" in roles:
		# Honor explicit Company User Permissions even for scoped System Managers
		up_cos = frappe.get_all(
			"User Permission",
			filters={"user": user, "allow": "Company", "apply_to_all_doctypes": 1},
			pluck="for_value",
			ignore_permissions=True,
		)
		if up_cos:
			companies = sorted(set(up_cos))
		else:
			companies = frappe.get_all("Company", pluck="name", order_by="name asc", ignore_permissions=True)
	else:
		from family_erp.utils.family_group import get_head_manageable_companies

		allowed_cos = set(
			frappe.get_all(
				"User Permission",
				filters={"user": user, "allow": "Company", "apply_to_all_doctypes": 1},
				pluck="for_value",
				ignore_permissions=True,
			)
		)
		allowed_cos.update(get_head_manageable_companies(user))
		if portal_company:
			allowed_cos.add(portal_company)
		companies = sorted(allowed_cos)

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

	nw_by_co = {}
	liq_by_co = {}
	cc_by_co = {}
	ie_by_co = {}
	rent_by_co = {}
	if companies:
		comp_tuple = tuple(companies)
		for r in frappe.db.sql(
			"""SELECT gle.company, acc.root_type, COALESCE(SUM(gle.debit - gle.credit), 0) AS net
			   FROM `tabGL Entry` gle
			   INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company IN %s AND gle.is_cancelled = 0
			     AND acc.root_type IN ('Asset', 'Liability')
			   GROUP BY gle.company, acc.root_type""",
			(comp_tuple,),
			as_dict=True,
		):
			nw_by_co.setdefault(r.company, []).append(r)

		for r in frappe.db.sql(
			f"""SELECT gle.company, COALESCE(SUM(gle.debit - gle.credit), 0) AS bal
			    FROM `tabGL Entry` gle
			    INNER JOIN `tabAccount` acc ON acc.name = gle.account
			    WHERE gle.company IN %s AND gle.is_cancelled = 0
			      AND acc.account_type IN ('Bank', 'Cash') AND acc.is_group = 0
			      AND {LIQUID_ACCOUNT_NOT_CLEARING_SQL}
			    GROUP BY gle.company""",
			(comp_tuple,),
			as_dict=True,
		):
			liq_by_co[r.company] = round(flt(r.bal), 2)

		for r in frappe.db.sql(
			"""SELECT gle.company, acc.name, COALESCE(SUM(gle.credit - gle.debit), 0) AS owed
			   FROM `tabGL Entry` gle
			   INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company IN %s AND gle.is_cancelled = 0 AND acc.is_group = 0
			     AND (acc.account_type = 'Credit Card'
			       OR (acc.root_type = 'Liability' AND (
			         LOWER(acc.account_name) LIKE '%%credit card%%'
			         OR LOWER(acc.account_name) LIKE '%%card%%'
			         OR LOWER(COALESCE(acc.parent_account, '')) LIKE '%%credit card%%'
			       )))
			   GROUP BY gle.company, acc.name""",
			(comp_tuple,),
			as_dict=True,
		):
			if flt(r.owed) > 0:
				cc_by_co[r.company] = round(cc_by_co.get(r.company, 0.0) + flt(r.owed), 2)

		for r in frappe.db.sql(
			"""SELECT gle.company, acc.root_type,
			          SUM(gle.credit - gle.debit) AS cr_net,
			          SUM(gle.debit - gle.credit) AS dr_net
			   FROM `tabGL Entry` gle
			   INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company IN %s AND gle.is_cancelled = 0
			     AND gle.voucher_type != 'Period Closing Voucher'
			     AND gle.posting_date >= %s
			     AND acc.root_type IN ('Income', 'Expense')
			   GROUP BY gle.company, acc.root_type""",
			(comp_tuple, m_start),
			as_dict=True,
		):
			ie_by_co.setdefault(r.company, []).append(r)

		for r in frappe.db.sql(
			"""SELECT owner_company, COALESCE(SUM(rent_amount), 0) AS tot
			   FROM `tabTenant Monthly Bill`
			   WHERE owner_company IN %s AND docstatus = 1 AND posting_date >= %s
			   GROUP BY owner_company""",
			(comp_tuple, fy_start),
			as_dict=True,
		):
			rent_by_co[r.owner_company] = round(flt(r.tot), 2)

	for comp in companies:
		gl_nw = nw_by_co.get(comp, [])
		assets = sum(flt(r.net) for r in gl_nw if r.root_type == "Asset")
		liabs = sum(-flt(r.net) for r in gl_nw if r.root_type == "Liability")
		ledger_nw = round(assets - liabs, 2)

		liquid_cash = liq_by_co.get(comp, 0.0)
		cc_owed = cc_by_co.get(comp, 0.0)

		ie = ie_by_co.get(comp, [])
		m_inc = round(sum(flt(r.cr_net) for r in ie if r.root_type == "Income"), 2)
		m_exp = round(sum(flt(r.dr_net) for r in ie if r.root_type == "Expense"), 2)

		# Manual holdings stored in DefaultValue (exclude linked_account items already in ledger)
		holdings_raw = frappe.db.get_default(f"family_holdings::{comp}") or "[]"
		try:
			h_items = json.loads(holdings_raw)
			holdings_val = round(
				sum(
					flt(x.get("current_value"))
					for x in h_items
					if isinstance(x, dict) and not str(x.get("linked_account") or "").strip()
				),
				2,
			)
		except Exception:
			holdings_val = 0.0

		fy_rent = rent_by_co.get(comp, 0.0)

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

	can_multi = len(companies) > 1 or has_cross_company_property_access()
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
	negative_amortization = False
	first_int = round(bal * r, 2) if bal > 0 else 0.0
	first_prin = round(max(0.0, emi - first_int), 2)
	while bal > 0.5 and months < 600:
		interest = bal * r
		prin = emi - interest
		if prin <= 0:
			negative_amortization = True
			months = None
			tot_int = None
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
		"total_interest_left": round(tot_int, 2) if tot_int is not None else None,
		"next_interest": first_int,
		"next_principal": first_prin,
		"negative_amortization": negative_amortization,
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
			SELECT gle.account, gle.posting_date, ROUND(gle.credit, 2) AS amt
			FROM `tabGL Entry` gle
			LEFT JOIN `tabAccount` ag ON ag.name = gle.against
			WHERE gle.company = %(company)s
				AND gle.is_cancelled = 0
				AND gle.account IN %(accounts)s
				AND gle.credit > 0
				AND (
					(ag.root_type = 'Expense' AND LOWER(IFNULL(ag.account_name, '')) LIKE '%%interest%%')
					OR LOWER(IFNULL(gle.against, '')) LIKE '%%interest%%'
				)
			ORDER BY gle.posting_date DESC, gle.creation DESC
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

		# Batch-fetch balances as of each loan's latest posted interest date to estimate annualized rate
		target_dates = {acct: info["last_date"] for acct, info in int_info_map.items() if info["last_amount"] > 0 and info["last_date"]}
		if target_dates:
			max_int_date = max(target_dates.values())
			hist_rows = frappe.db.sql(
				"""
				SELECT account, posting_date, (credit - debit) AS delta
				FROM `tabGL Entry`
				WHERE company = %(company)s
					AND is_cancelled = 0
					AND account IN %(accounts)s
					AND posting_date <= %(max_dt)s
				""",
				{"company": company, "accounts": tuple(target_dates.keys()), "max_dt": max_int_date},
				as_dict=True,
			)
			bal_as_of = {}
			for hr in hist_rows:
				if str(hr.posting_date) <= target_dates[hr.account]:
					bal_as_of[hr.account] = bal_as_of.get(hr.account, 0.0) + flt(hr.delta)
			for acct, d_str in target_dates.items():
				info = int_info_map[acct]
				d_obj = getdate(d_str)
				days_in_mo = calendar.monthrange(d_obj.year, d_obj.month)[1]
				bal_val = bal_as_of.get(acct, 0.0) - flt(info["last_amount"])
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
		effective_principal = max(0.0, live_bal) if has_live else flt(ln.get("principal"))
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
			est_24b += m["next_interest"] * min(12, m["months_left"] if m["months_left"] is not None else 12)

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
	import math

	try:
		data = json.loads(loan_json) if isinstance(loan_json, str) else (loan_json or {})
	except (ValueError, TypeError):
		frappe.throw(_("Invalid loan_json payload."), frappe.ValidationError)
	if not isinstance(data, dict):
		frappe.throw(_("loan_json must be a JSON object."), frappe.ValidationError)
	name = str(data.get("name") or "").strip()
	if not name:
		frappe.throw(_("Loan Name is required."))
	lid = str(data.get("id") or "").strip() or uuid.uuid4().hex[:10]
	liab_acct = str(data.get("liability_account") or "").strip()
	if liab_acct:
		acct_row = _validate_account_belongs_to(liab_acct, company, "Liability Account")
		if acct_row.root_type != "Liability":
			frappe.throw(_("Linked loan account must be a Liability account."), frappe.ValidationError)
	rec_rule = str(data.get("recurring_rule") or "").strip()
	if rec_rule:
		rec_company = frappe.db.get_value("Family Recurring Rule", rec_rule, "company")
		if not rec_company:
			frappe.throw(_("Recurring Rule '{0}' does not exist.").format(rec_rule), frappe.ValidationError)
		if rec_company != company:
			frappe.throw(_("Recurring Rule '{0}' belongs to another company.").format(rec_rule), frappe.PermissionError)
	principal = flt(data.get("principal"))
	annual_rate = flt(data.get("annual_rate"))
	rem_months_raw = flt(data.get("remaining_months") or 12)
	emi = flt(data.get("emi"))
	if not all(math.isfinite(x) for x in (principal, annual_rate, rem_months_raw, emi)):
		frappe.throw(_("Loan numeric fields must be finite numbers."), frappe.ValidationError)
	annual_rate = min(max(0.0, annual_rate), 100.0)
	rem_months = min(max(1, int(rem_months_raw)), 600)
	entry = {
		"id": lid,
		"name": name[:80],
		"loan_type": str(data.get("loan_type") or "Home Loan")[:40],
		"lender": str(data.get("lender") or "")[:60],
		"principal": round(max(0.0, principal), 2),
		"annual_rate": round(annual_rate, 3),
		"remaining_months": rem_months,
		"emi": round(max(0.0, emi), 2),
		"liability_account": liab_acct,
		"recurring_rule": rec_rule,
	}

	def _updater(cur):
		items = cur if isinstance(cur, list) else []
		for i, ex in enumerate(items):
			if ex.get("id") == lid:
				items[i] = entry
				return items
		items.append(entry)
		return items

	_locked_update_default_json(_loans_key(company), _updater, default=[])
	return {"ok": True, "loan": entry}


@frappe.whitelist(methods=["POST"])
def delete_loan(loan_id):
	"""Delete a saved loan."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	target = str(loan_id or "").strip()
	_locked_update_default_json(
		_loans_key(company),
		lambda cur: [x for x in (cur if isinstance(cur, list) else []) if x.get("id") != target],
		default=[],
	)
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
	neg_amort = bool(base["negative_amortization"] or after["negative_amortization"])
	if base["months_left"] is not None and after["months_left"] is not None:
		months_saved = max(0, base["months_left"] - after["months_left"])
	else:
		months_saved = None
	if base["total_interest_left"] is not None and after["total_interest_left"] is not None:
		interest_saved = round(max(0.0, base["total_interest_left"] - after["total_interest_left"]), 2)
	else:
		interest_saved = None
	return {
		"ok": True,
		"loan_name": ln.get("name"),
		"prepay_amount": round(prepay, 2),
		"negative_amortization": neg_amort,
		"base_months": base["months_left"],
		"new_months": after["months_left"],
		"months_saved": months_saved,
		"base_interest": base["total_interest_left"],
		"new_interest": after["total_interest_left"],
		"interest_saved": interest_saved,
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


def _run_refresh_mf_navs(company):
	"""Fetch latest AMFI NAVs outside the lock and merge atomically via locked_update_default_json."""
	key = f"family_holdings::{company}"
	raw = frappe.db.get_default(key) or "[]"
	try:
		items = json.loads(raw)
		if not isinstance(items, list):
			items = []
	except Exception:
		items = []

	import re

	needed_mf = {}
	needed_stocks = {}
	for h in items:
		hid = h.get("id")
		units = flt(h.get("units"))
		if not hid or units <= 0:
			continue
		code = str(h.get("scheme_code") or "").strip()
		ticker = str(h.get("ticker") or "").strip().upper()
		if code and code.isdigit():
			needed_mf.setdefault(code, []).append((hid, h.get("name")))
		elif ticker and re.fullmatch(r"[A-Z0-9._\-]{1,24}", ticker):
			needed_stocks.setdefault(ticker, []).append((hid, h.get("name")))

	nav_by_code = {}
	stock_by_ticker = {}
	errors = []
	if needed_mf:
		# Batch-fetch official AMFI NAVAll.txt once (much faster and more reliable than N per-scheme HTTP calls)
		try:
			req = urllib.request.Request("https://www.amfiindia.com/spages/NAVAll.txt", headers={"User-Agent": "Mozilla/5.0"})
			with urllib.request.urlopen(req, timeout=12) as resp:
				raw_txt = resp.read().decode("utf-8", errors="replace")
			for line in raw_txt.splitlines():
				if ";" not in line:
					continue
				parts = line.split(";")
				if len(parts) < 5:
					continue
				c = parts[0].strip()
				if c in needed_mf:
					nv = flt(parts[4].strip())
					if nv > 0:
						nav_by_code[c] = round(nv, 4)
		except Exception as e:
			errors.append(f"AMFI feed: {e}")

		# Fallback to api.mfapi.in only for scheme codes not resolved from AMFI
		for code in needed_mf:
			if code in nav_by_code:
				continue
			try:
				with urllib.request.urlopen(f"https://api.mfapi.in/mf/{urllib.parse.quote(code, safe='')}/latest", timeout=6) as resp:
					payload = json.loads(resp.read().decode("utf-8"))
				nav_rows = payload.get("data") or []
				if nav_rows:
					nv = flt(nav_rows[0].get("nav"))
					if nv > 0:
						nav_by_code[code] = round(nv, 4)
			except Exception as e:
				label = needed_mf[code][0][1] if needed_mf[code] else code
				errors.append(f"{label}: {e}")

	for ticker in needed_stocks:
		try:
			url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ticker, safe='.')}?range=1d&interval=1d"
			req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
			with urllib.request.urlopen(req, timeout=8) as resp:
				payload = json.loads(resp.read().decode("utf-8"))
			meta = ((payload.get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
			px = flt(meta.get("regularMarketPrice"))
			if px > 0:
				stock_by_ticker[ticker] = round(px, 4)
		except Exception as e:
			label = needed_stocks[ticker][0][1] if needed_stocks[ticker] else ticker
			errors.append(f"{label}: {e}")

	nav_updates = {
		hid: (nav_by_code[code], "mf")
		for code, targets in needed_mf.items()
		if code in nav_by_code
		for hid, _nm in targets
	}
	for ticker, targets in needed_stocks.items():
		if ticker in stock_by_ticker:
			for hid, _nm in targets:
				nav_updates[hid] = (stock_by_ticker[ticker], "stock")

	updated_mf = 0
	updated_stocks = 0
	if nav_updates:
		today_str = str(today())

		def _merge_navs(cur):
			nonlocal updated_mf, updated_stocks
			cur_list = cur if isinstance(cur, list) else []
			mf_cnt = 0
			st_cnt = 0
			for h in cur_list:
				hid = h.get("id")
				if hid in nav_updates and flt(h.get("units")) > 0:
					px, kind = nav_updates[hid]
					h["last_nav"] = px
					h["current_value"] = round(flt(h.get("units")) * px, 2)
					h["updated_on"] = today_str
					if kind == "stock":
						st_cnt += 1
					else:
						mf_cnt += 1
			updated_mf = mf_cnt
			updated_stocks = st_cnt
			return cur_list

		_locked_update_default_json(key, _merge_navs, default=[])
		frappe.db.commit()
	return {
		"ok": True,
		"updated": updated_mf + updated_stocks,
		"updated_mf": updated_mf,
		"updated_stocks": updated_stocks,
		"errors": errors,
	}


@frappe.whitelist(methods=["POST"])
def refresh_mf_navs(run_async=0):
	"""Refresh current_value of all Mutual Fund holdings that have scheme_code and units."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	if cint(run_async):
		frappe.enqueue(
			"family_erp.api.tier2._run_refresh_mf_navs",
			company=company,
			queue="short",
			enqueue_after_commit=True,
		)
		return {"ok": True, "queued": True, "updated": 0, "errors": []}
	return _run_refresh_mf_navs(company)


# ---------- 4. Multi-Currency FX Rates & Converter ----------
_DEFAULT_FX = {"USD": 84.5, "AED": 23.0, "EUR": 91.0, "GBP": 107.0, "SGD": 63.0, "INR": 1.0}


def _fx_cache_key(company=None):
	if company:
		try:
			from family_erp.utils.family_group import get_family_group_for_company

			fg = get_family_group_for_company(company)
			if fg:
				return f"family_erp_fx_rates_inr::{fg.name}"
		except Exception:
			pass
	return "family_erp_fx_rates_inr"


def _read_fx_rates_cached(company=None):
	key = _fx_cache_key(company)
	raw = frappe.db.get_default(key)
	if not raw and key != "family_erp_fx_rates_inr":
		raw = frappe.db.get_default("family_erp_fx_rates_inr")
	rates = dict(_DEFAULT_FX)
	if raw:
		try:
			parsed = json.loads(raw)
			if isinstance(parsed, dict):
				rates.update({k: flt(v) for k, v in parsed.items() if flt(v) > 0})
		except Exception as exc:
			frappe.logger("family_erp").warning(f"Failed to parse FX rates JSON: {exc}")
	return key, rates


@frappe.whitelist()
def get_fx_rates(refresh=0):
	"""Return cached INR exchange rates (scoped by Family Group with global fallback)."""
	company, _cw = _resolve_portal_company()
	_key, rates = _read_fx_rates_cached(company=company)
	return {"ok": True, "rates": rates, "live_error": ""}


@frappe.whitelist(methods=["POST"])
def refresh_fx_rates():
	"""Fetch live INR exchange rates from open.er-api.com and persist them for caller's Family Group."""
	company, _cw = _resolve_portal_company()
	if "System Manager" not in set(frappe.get_roles(frappe.session.user)):
		frappe.throw(_("Only System Managers can refresh global FX rates."), frappe.PermissionError)
	key, rates = _read_fx_rates_cached(company=company)
	live_error = ""
	try:
		with urllib.request.urlopen("https://open.er-api.com/v6/latest/INR", timeout=6) as resp:
			payload = json.loads(resp.read().decode("utf-8"))
		inr_map = payload.get("rates") or {}
		fetched = {}
		for cur in ("USD", "AED", "EUR", "GBP", "SGD"):
			val = flt(inr_map.get(cur))
			if val > 0:
				fetched[cur] = round(1.0 / val, 4)
		if fetched:
			def _merge_fx(cur_data):
				merged = dict(_DEFAULT_FX)
				if isinstance(cur_data, dict):
					merged.update({k: flt(v) for k, v in cur_data.items() if flt(v) > 0})
				merged.update(fetched)
				merged["INR"] = 1.0
				return merged

			rates = _locked_update_default_json(key, _merge_fx, default=_DEFAULT_FX)
	except Exception as e:
		live_error = str(e)
	return {"ok": True, "rates": rates, "live_error": live_error}


@frappe.whitelist(methods=["POST"])
def save_fx_rate(currency, rate):
	"""Persist a manual INR exchange rate override for caller's Family Group (System Manager only)."""
	company, _cw = _resolve_portal_company()
	if "System Manager" not in set(frappe.get_roles(frappe.session.user)):
		frappe.throw(_("Only System Managers can modify global FX rates."), frappe.PermissionError)
	cur = str(currency or "").strip().upper()
	if cur not in ("USD", "AED", "EUR", "GBP", "SGD"):
		frappe.throw(_("Unsupported currency."))
	val = round(flt(rate), 4)
	if val <= 0:
		frappe.throw(_("Exchange rate must be greater than zero."))
	key = _fx_cache_key(company)

	def _update_fx(cur_data):
		merged = dict(_DEFAULT_FX)
		if isinstance(cur_data, dict):
			merged.update({k: flt(v) for k, v in cur_data.items() if flt(v) > 0})
		merged[cur] = val
		merged["INR"] = 1.0
		return merged

	rates = _locked_update_default_json(key, _update_fx, default=_DEFAULT_FX)
	return {"ok": True, "currency": cur, "rate": val, "rates": rates}
