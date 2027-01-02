# -*- coding: utf-8 -*-
"""Multi-Year Financial Insights & Analytics API for Family ERP Portal."""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import add_months, flt, getdate, today


def _cagr(start_val: float, end_val: float, years: int) -> float | None:
	if years <= 0 or start_val <= 0 or end_val <= 0:
		return None
	try:
		return round(((end_val / start_val) ** (1.0 / years) - 1.0) * 100.0, 2)
	except Exception:
		return None


@frappe.whitelist()
def get_financial_insights(company=None):
	"""Return comprehensive multi-year visual insights from GL Entry history."""
	from family_erp.api.portal import _resolve_portal_company
	resolved_company, _can_write = _resolve_portal_company()
	if company and company != resolved_company:
		if frappe.session.user == "Administrator" or "System Manager" in frappe.get_roles():
			resolved_company = company
		else:
			frappe.throw(_("You do not have permission to view another company."), frappe.PermissionError)
	company = resolved_company

	today_d = getdate(today())
	t12_start = add_months(today_d, -12)
	p12_start = add_months(today_d, -24)

	# 1. Annual Income & Expense Series (all years)
	yr_rows = frappe.db.sql(
		"""SELECT YEAR(g.posting_date) AS yr,
		          a.root_type,
		          COALESCE(SUM(CASE WHEN a.root_type = 'Income' THEN g.credit - g.debit ELSE g.debit - g.credit END), 0) AS amt
		   FROM `tabGL Entry` g
		   JOIN `tabAccount` a ON a.name = g.account
		   WHERE g.company = %s AND g.is_cancelled = 0
		     AND a.root_type IN ('Income', 'Expense')
		     AND g.posting_date <= %s
		   GROUP BY YEAR(g.posting_date), a.root_type
		   ORDER BY yr ASC""",
		(company, today_d),
		as_dict=True,
	)
	yr_map: dict[int, dict[str, float]] = {}
	for r in yr_rows:
		yr = int(r.yr)
		slot = yr_map.setdefault(yr, {"income": 0.0, "expense": 0.0})
		if r.root_type == "Income":
			slot["income"] += flt(r.amt)
		else:
			slot["expense"] += flt(r.amt)

	annual_series = []
	prev_inc = prev_exp = None
	for yr in sorted(yr_map.keys()):
		inc = round(max(0.0, yr_map[yr]["income"]), 2)
		exp = round(max(0.0, yr_map[yr]["expense"]), 2)
		sav = round(inc - exp, 2)
		sr = round((sav / inc) * 100.0, 1) if inc > 0 else 0.0
		yoy_inc = round(((inc - prev_inc) / prev_inc) * 100.0, 1) if (prev_inc and prev_inc > 0) else None
		yoy_exp = round(((exp - prev_exp) / prev_exp) * 100.0, 1) if (prev_exp and prev_exp > 0) else None
		annual_series.append({
			"year": yr,
			"is_ytd": yr == today_d.year and (today_d.month < 12 or today_d.day < 28),
			"income": inc,
			"expense": exp,
			"savings": sav,
			"savings_rate_pct": sr,
			"yoy_income_pct": yoy_inc,
			"yoy_expense_pct": yoy_exp,
		})
		prev_inc, prev_exp = inc, exp

	full_years = [x for x in annual_series if not x["is_ytd"] and x["income"] > 1000]
	income_cagr = expense_cagr = None
	cagr_span = 0
	if len(full_years) >= 2:
		first_y, last_y = full_years[0], full_years[-1]
		cagr_span = last_y["year"] - first_y["year"]
		income_cagr = _cagr(first_y["income"], last_y["income"], cagr_span)
		expense_cagr = _cagr(first_y["expense"], last_y["expense"], cagr_span)

	# 2. Trailing 12m Income / Expense & Savings Rate
	t12_rows = frappe.db.sql(
		"""SELECT a.root_type,
		          COALESCE(SUM(CASE WHEN a.root_type = 'Income' THEN g.credit - g.debit ELSE g.debit - g.credit END), 0) AS amt
		   FROM `tabGL Entry` g
		   JOIN `tabAccount` a ON a.name = g.account
		   WHERE g.company = %s AND g.is_cancelled = 0
		     AND a.root_type IN ('Income', 'Expense')
		     AND g.posting_date > %s AND g.posting_date <= %s
		   GROUP BY a.root_type""",
		(company, t12_start, today_d),
		as_dict=True,
	)
	inc_12m = exp_12m = 0.0
	for r in t12_rows:
		if r.root_type == "Income":
			inc_12m = max(0.0, flt(r.amt))
		else:
			exp_12m = max(0.0, flt(r.amt))
	savings_rate_12m = round(((inc_12m - exp_12m) / inc_12m) * 100.0, 1) if inc_12m > 0 else 0.0

	# 3. Net Worth Trend (cumulative Assets & Liabilities at year-end)
	bs_yr_rows = frappe.db.sql(
		"""SELECT YEAR(g.posting_date) AS yr,
		          a.root_type,
		          COALESCE(SUM(g.debit - g.credit), 0) AS net_dr
		   FROM `tabGL Entry` g
		   JOIN `tabAccount` a ON a.name = g.account
		   WHERE g.company = %s AND g.is_cancelled = 0
		     AND a.root_type IN ('Asset', 'Liability')
		     AND g.posting_date <= %s
		   GROUP BY YEAR(g.posting_date), a.root_type
		   ORDER BY yr ASC""",
		(company, today_d),
		as_dict=True,
	)
	bs_delta: dict[int, dict[str, float]] = {}
	for r in bs_yr_rows:
		slot = bs_delta.setdefault(int(r.yr), {"Asset": 0.0, "Liability": 0.0})
		slot[r.root_type] += flt(r.net_dr)

	net_worth_series = []
	cum_a = cum_l = 0.0
	for yr in sorted(bs_delta.keys()):
		cum_a += bs_delta[yr]["Asset"]
		cum_l += -bs_delta[yr]["Liability"]
		net_worth_series.append({
			"year": yr,
			"assets": round(cum_a, 2),
			"liabilities": round(max(0.0, cum_l), 2),
			"net_worth": round(cum_a - max(0.0, cum_l), 2),
		})

	# 4. Current Asset Allocation & Debt Breakdown
	acct_bals = frappe.db.sql(
		"""SELECT a.name, a.account_name, a.parent_account, a.account_type, a.root_type,
		          COALESCE(SUM(g.debit - g.credit), 0) AS bal
		   FROM `tabGL Entry` g
		   JOIN `tabAccount` a ON a.name = g.account
		   WHERE g.company = %s AND g.is_cancelled = 0
		     AND a.root_type IN ('Asset', 'Liability')
		     AND g.posting_date <= %s
		   GROUP BY a.name, a.account_name, a.parent_account, a.account_type, a.root_type""",
		(company, today_d),
		as_dict=True,
	)
	jmeta = {}
	try:
		jmeta = json.loads(frappe.db.get_default(f"family_jewellery_meta::{company}") or "{}") or {}
	except Exception:
		jmeta = {}

	alloc = {
		"Real Estate": 0.0,
		"Investments & MF": 0.0,
		"Gold & Jewellery": 0.0,
		"Cash & Bank": 0.0,
		"Other Assets": 0.0,
	}
	debt = {
		"Home / Property Loans": 0.0,
		"Education Loans": 0.0,
		"Credit Cards": 0.0,
		"Other Liabilities": 0.0,
	}
	liquid_cash = 0.0
	arb_liquid = 0.0
	total_assets = 0.0
	total_liabilities = 0.0

	for r in acct_bals:
		nm = (r.account_name or r.name or "").lower()
		par = (r.parent_account or "").lower()
		at = (r.account_type or "").lower()
		if r.root_type == "Asset":
			val = flt(r.bal)
			if val <= 0.01:
				continue
			total_assets += val
			if r.name in jmeta or "jewel" in nm or "gold coin" in nm or "g etf" in nm:
				alloc["Gold & Jewellery"] += val
			elif "property" in nm or "flat" in nm or "fixed asset" in par:
				alloc["Real Estate"] += val
			elif at in ("bank", "cash") or "bank account" in par or "cash in hand" in par or "wallet" in par:
				alloc["Cash & Bank"] += val
				liquid_cash += val
			elif "investment" in par or "provident fund" in nm or "mutual fund" in nm or "groww" in nm or "demat" in nm:
				alloc["Investments & MF"] += val
				if "arbitrage" in nm or "liquid" in nm:
					arb_liquid += val
			else:
				alloc["Other Assets"] += val
		else:
			val = -flt(r.bal)
			if val <= 0.01:
				continue
			total_liabilities += val
			if "credit card" in par or at == "credit card" or "credit card" in nm:
				debt["Credit Cards"] += val
			elif "education" in nm or "canara" in nm:
				debt["Education Loans"] += val
			elif "loan" in par or "mortgage" in par or "loan" in nm:
				debt["Home / Property Loans"] += val
			else:
				debt["Other Liabilities"] += val

	if arb_liquid <= 0 and frappe.db.exists("DocType", "Family Investment Holding"):
		arb_rows = frappe.db.sql(
			"""SELECT COALESCE(SUM(current_value), 0)
			   FROM `tabFamily Investment Holding`
			   WHERE company = %s AND (LOWER(scheme_name) LIKE '%%arbitrage%%' OR LOWER(scheme_name) LIKE '%%liquid%%')""",
			(company,),
		)
		arb_liquid = flt(arb_rows[0][0]) if arb_rows else 0.0

	net_worth = round(total_assets - total_liabilities, 2)
	debt_to_asset = round((total_liabilities / total_assets) * 100.0, 1) if total_assets > 0 else 0.0
	avg_monthly_exp = exp_12m / 12.0 if exp_12m > 0 else 0.0
	runway_months = round((liquid_cash + arb_liquid) / avg_monthly_exp, 1) if avg_monthly_exp > 0 else 0.0

	# 5. Category Movers (Trailing 12m vs Prior 12m)
	mover_rows = frappe.db.sql(
		"""SELECT a.account_name,
		          SUM(CASE WHEN g.posting_date > %s AND g.posting_date <= %s THEN g.debit - g.credit ELSE 0 END) AS t12,
		          SUM(CASE WHEN g.posting_date > %s AND g.posting_date <= %s THEN g.debit - g.credit ELSE 0 END) AS p12
		   FROM `tabGL Entry` g
		   JOIN `tabAccount` a ON a.name = g.account
		   WHERE g.company = %s AND g.is_cancelled = 0
		     AND a.root_type = 'Expense'
		     AND g.posting_date > %s AND g.posting_date <= %s
		   GROUP BY a.account_name""",
		(t12_start, today_d, p12_start, t12_start, company, p12_start, today_d),
		as_dict=True,
	)
	movers = []
	for r in mover_rows:
		t12 = round(max(0.0, flt(r.t12)), 2)
		p12 = round(max(0.0, flt(r.p12)), 2)
		delta = round(t12 - p12, 2)
		if abs(delta) < 1000:
			continue
		pct = round((delta / p12) * 100.0, 1) if p12 > 0 else None
		movers.append({"category": r.account_name, "t12": t12, "p12": p12, "delta": delta, "pct": pct})
	top_increases = sorted([m for m in movers if m["delta"] > 0], key=lambda x: x["delta"], reverse=True)[:6]
	top_decreases = sorted([m for m in movers if m["delta"] < 0], key=lambda x: x["delta"])[:6]

	alloc_list = [
		{"label": k, "value": round(v, 2), "pct": round((v / total_assets) * 100.0, 1) if total_assets > 0 else 0.0}
		for k, v in alloc.items()
		if v > 0.01
	]
	alloc_list.sort(key=lambda x: x["value"], reverse=True)

	debt_list = [
		{"label": k, "value": round(v, 2), "pct": round((v / total_liabilities) * 100.0, 1) if total_liabilities > 0 else 0.0}
		for k, v in debt.items()
		if v > 0.01
	]
	debt_list.sort(key=lambda x: x["value"], reverse=True)

	return {
		"ok": True,
		"company": company,
		"as_of": str(today_d),
		"kpis": {
			"net_worth": net_worth,
			"total_assets": round(total_assets, 2),
			"total_liabilities": round(total_liabilities, 2),
			"debt_to_asset_pct": debt_to_asset,
			"inc_12m": round(inc_12m, 2),
			"exp_12m": round(exp_12m, 2),
			"savings_rate_12m_pct": savings_rate_12m,
			"avg_monthly_exp": round(avg_monthly_exp, 2),
			"liquid_cash": round(liquid_cash, 2),
			"arb_liquid": round(arb_liquid, 2),
			"runway_months": runway_months,
			"income_cagr_pct": income_cagr,
			"expense_cagr_pct": expense_cagr,
			"cagr_span_years": cagr_span,
		},
		"annual_series": annual_series,
		"net_worth_series": net_worth_series,
		"allocation": alloc_list,
		"debt_breakdown": debt_list,
		"top_increases": top_increases,
		"top_decreases": top_decreases,
	}
