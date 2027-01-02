# -*- coding: utf-8 -*-
"""Multi-Year Financial Insights & Analytics API for Family ERP Portal."""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import add_months, flt, getdate, today


def _prefs_key(company: str) -> str:
	return f"family_insights_prefs::{company}"


def _load_insights_prefs(company: str) -> dict:
	try:
		data = json.loads(frappe.db.get_default(_prefs_key(company)) or "{}") or {}
	except Exception:
		data = {}
	return {
		"category_buckets": data.get("category_buckets") if isinstance(data.get("category_buckets"), dict) else {},
		"cycle_years": data.get("cycle_years") if isinstance(data.get("cycle_years"), dict) else {},
		"muted_notes": data.get("muted_notes") if isinstance(data.get("muted_notes"), list) else [],
	}


@frappe.whitelist(methods=["POST"])
def save_insight_preference(action: str, key: str = "", value: str = ""):
	"""Persist user feedback on Insights categories, multi-year cycles, and muted advice notes."""
	from family_erp.api.portal import _resolve_portal_company
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	prefs = _load_insights_prefs(company)
	act = str(action or "").strip().lower()
	k = str(key or "").strip()
	v = str(value or "").strip().lower()

	if act == "set_bucket" and k:
		if v in ("", "auto", "default"):
			prefs["category_buckets"].pop(k, None)
		elif v in ("needs", "wants", "fixed", "charity", "exclude"):
			prefs["category_buckets"][k] = v
	elif act == "set_cycle" and k:
		try:
			yrs = int(float(v or 1))
		except Exception:
			yrs = 1
		if yrs <= 1:
			prefs["cycle_years"].pop(k, None)
		else:
			prefs["cycle_years"][k] = min(10, yrs)
	elif act == "mute_note" and k:
		if k not in prefs["muted_notes"]:
			prefs["muted_notes"].append(k)
	elif act == "unmute_all":
		prefs["muted_notes"] = []
	elif act == "reset_all":
		prefs = {"category_buckets": {}, "cycle_years": {}, "muted_notes": []}
	else:
		frappe.throw(_("Invalid insight preference action."))

	frappe.db.set_default(_prefs_key(company), json.dumps(prefs))
	frappe.db.commit()
	return {"ok": True, "prefs": prefs}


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

	# 1. Annual Income & Expense Series (all years, auto-detect partial years with <12 active months)
	yr_rows = frappe.db.sql(
		"""SELECT YEAR(g.posting_date) AS yr,
		          a.root_type,
		          COALESCE(SUM(CASE WHEN a.root_type = 'Income' THEN g.credit - g.debit ELSE g.debit - g.credit END), 0) AS amt,
		          COUNT(DISTINCT MONTH(g.posting_date)) AS active_months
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
		slot = yr_map.setdefault(yr, {"income": 0.0, "expense": 0.0, "months": 0})
		slot["months"] = max(slot["months"], int(r.active_months or 0))
		if r.root_type == "Income":
			slot["income"] += flt(r.amt)
		else:
			slot["expense"] += flt(r.amt)

	annual_series = []
	prev_inc = prev_exp = None
	prev_is_partial = True
	for yr in sorted(yr_map.keys()):
		inc = round(max(0.0, yr_map[yr]["income"]), 2)
		exp = round(max(0.0, yr_map[yr]["expense"]), 2)
		sav = round(inc - exp, 2)
		sr = round((sav / inc) * 100.0, 1) if inc > 0 else 0.0
		is_partial = (yr_map[yr]["months"] < 12) or (yr == today_d.year and (today_d.month < 12 or today_d.day < 28))
		yoy_inc = round(((inc - prev_inc) / prev_inc) * 100.0, 1) if (not is_partial and not prev_is_partial and prev_inc and prev_inc > 0) else None
		yoy_exp = round(((exp - prev_exp) / prev_exp) * 100.0, 1) if (not is_partial and not prev_is_partial and prev_exp and prev_exp > 0) else None
		annual_series.append({
			"year": yr,
			"is_ytd": is_partial,
			"active_months": yr_map[yr]["months"],
			"income": inc,
			"expense": exp,
			"savings": sav,
			"savings_rate_pct": sr,
			"yoy_income_pct": yoy_inc,
			"yoy_expense_pct": yoy_exp,
		})
		prev_inc, prev_exp, prev_is_partial = inc, exp, is_partial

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
		"Family Loans": 0.0,
		"Education Loans": 0.0,
		"Tenant Security Deposits": 0.0,
		"Credit Cards": 0.0,
		"Other Liabilities": 0.0,
	}
	liquid_cash = 0.0
	fd_liquid = 0.0
	arb_liquid = 0.0
	short_term_liquid = 0.0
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
			elif "fixed deposit" in nm or " fd" in nm or nm.startswith("fd "):
				alloc["Investments & MF"] += val
				fd_liquid += val
			elif "investment" in par or "provident fund" in nm or "mutual fund" in nm or "groww" in nm or "demat" in nm:
				alloc["Investments & MF"] += val
			else:
				alloc["Other Assets"] += val
		else:
			val = -flt(r.bal)
			if val <= 0.01:
				continue
			total_liabilities += val
			if "credit card" in par or at == "credit card" or "credit card" in nm:
				debt["Credit Cards"] += val
			elif "security deposit" in nm or "tenant" in nm:
				debt["Tenant Security Deposits"] += val
			elif "education" in nm or "canara" in nm:
				debt["Education Loans"] += val
			elif "saira" in nm or "saba abba" in nm or "farida" in nm or "family loan" in nm:
				debt["Family Loans"] += val
			elif "loan" in par or "mortgage" in par or "loan" in nm:
				debt["Home / Property Loans"] += val
			else:
				debt["Other Liabilities"] += val

	# Tier 2 & 3 liquid MF holdings from family_holdings::{company}
	try:
		holdings = json.loads(frappe.db.get_default(f"family_holdings::{company}") or "[]") or []
	except Exception:
		holdings = []
	for h in holdings:
		if not isinstance(h, dict):
			continue
		nm = str(h.get("name") or h.get("scheme_name") or "").lower()
		ac = str(h.get("asset_class") or h.get("category") or "").lower()
		val = max(0.0, flt(h.get("value") or h.get("current_value") or 0))
		if val <= 0:
			continue
		if any(k in nm or k in ac for k in ("arbitrage", "arbfd", "liquid", "overnight", "money market", "ultra short", "fixed deposit")):
			arb_liquid += val
		elif any(k in nm or k in ac for k in ("short term", "short duration")):
			short_term_liquid += val

	tier1_instant = round(liquid_cash, 2)
	tier2_near_liquid = round(fd_liquid + arb_liquid, 2)
	tier3_short_term = round(short_term_liquid, 2)
	total_liquidity = round(tier1_instant + tier2_near_liquid + tier3_short_term, 2)

	net_worth = round(total_assets - total_liabilities, 2)
	debt_to_asset = round((total_liabilities / total_assets) * 100.0, 1) if total_assets > 0 else 0.0
	avg_monthly_exp = exp_12m / 12.0 if exp_12m > 0 else 0.0
	runway_months = round(total_liquidity / avg_monthly_exp, 1) if avg_monthly_exp > 0 else 0.0
	instant_runway = round(tier1_instant / avg_monthly_exp, 1) if avg_monthly_exp > 0 else 0.0
	opt_cash_low = round(avg_monthly_exp * 1.0, 2)
	opt_cash_high = round(avg_monthly_exp * 1.5, 2)
	excess_cash = round(max(0.0, tier1_instant - opt_cash_high), 2)

	# 5. Industry-Standard Spending Breakdown: Needs / Wants / Fixed Obligations / Savings + Top Categories (T12m)
	prefs = _load_insights_prefs(company)
	cat_overrides = prefs["category_buckets"]
	cycle_overrides = prefs["cycle_years"]
	muted_notes = set(prefs["muted_notes"])

	t12_exp_rows = frappe.db.sql(
		"""SELECT a.account_name, a.account_type,
		          SUM(CASE WHEN g.posting_date > %s AND g.posting_date <= %s THEN g.debit - g.credit ELSE 0 END) AS t12,
		          SUM(CASE WHEN g.posting_date > %s AND g.posting_date <= %s THEN g.debit - g.credit ELSE 0 END) AS p12
		   FROM `tabGL Entry` g
		   JOIN `tabAccount` a ON a.name = g.account
		   WHERE g.company = %s AND g.is_cancelled = 0
		     AND a.root_type = 'Expense'
		     AND g.posting_date > %s AND g.posting_date <= %s
		   GROUP BY a.account_name, a.account_type""",
		(t12_start, today_d, p12_start, t12_start, company, p12_start, today_d),
		as_dict=True,
	)
	needs_t12 = wants_t12 = fixed_t12 = charity_t12 = employer_paid_t12 = 0.0
	tax_total_t12 = 0.0
	non_controllable = []
	top_categories = []

	for r in t12_exp_rows:
		t12 = round(max(0.0, flt(r.t12)), 2)
		p12 = round(max(0.0, flt(r.p12)), 2)
		delta = round(t12 - p12, 2)
		nm_l = (r.account_name or "").lower()
		is_tax = (r.account_type or "") == "Tax" or nm_l in ("income tax", "taxes", "property tax", "tds", "gst")
		is_salary_ded = "salary deduction" in nm_l
		if is_tax:
			tax_total_t12 += t12

		override = str(cat_overrides.get(r.account_name) or "").lower()
		if override in ("needs", "wants", "fixed", "charity", "exclude"):
			bucket = override
		elif "domestic help" in nm_l or "maid" in nm_l:
			bucket = "exclude"
		elif any(k in nm_l for k in ("zakaath", "zakat", "sadaqa", "charity", "donation")):
			bucket = "charity"
		elif is_tax or is_salary_ded or any(
			k in nm_l for k in ("education", "loan interest", "interest", "emi")
		):
			bucket = "fixed"
		elif any(
			k in nm_l
			for k in ("travel", "entertainment", "dining", "eating out", "restaurant", "gift", "pocket money", "vacation", "holiday", "hobby", "movie", "shopping")
		):
			bucket = "wants"
		else:
			bucket = "needs"

		cycle_yrs = max(1, min(10, int(cycle_overrides.get(r.account_name) or 1)))
		eff_t12 = round(t12 / cycle_yrs, 2)

		if bucket == "exclude":
			employer_paid_t12 += t12
			continue
		if bucket == "charity":
			charity_t12 += eff_t12
			if t12 > 0 or p12 > 0:
				pct = round((delta / p12) * 100.0, 1) if p12 > 0 else None
				non_controllable.append({
					"category": r.account_name,
					"bucket": "charity",
					"t12": t12,
					"p12": p12,
					"delta": delta,
					"pct": pct,
					"cycle_years": cycle_yrs,
				})
			continue
		if bucket == "fixed":
			fixed_t12 += eff_t12
			if (t12 > 0 or p12 > 0) and not is_salary_ded:
				pct = round((delta / p12) * 100.0, 1) if p12 > 0 else None
				non_controllable.append({
					"category": r.account_name,
					"bucket": "fixed",
					"t12": t12,
					"p12": p12,
					"delta": delta,
					"pct": pct,
					"cycle_years": cycle_yrs,
				})
			continue
		if t12 <= 0:
			continue
		if bucket == "wants":
			wants_t12 += eff_t12
		else:
			needs_t12 += eff_t12
		top_categories.append({
			"category": r.account_name,
			"bucket": "Wants" if bucket == "wants" else "Needs",
			"raw_bucket": bucket,
			"t12": t12,
			"monthly_avg": round(eff_t12 / 12.0, 2),
			"pct_of_income": round((eff_t12 / inc_12m) * 100.0, 1) if inc_12m > 0 else 0.0,
			"cycle_years": cycle_yrs,
		})

	non_controllable.sort(key=lambda x: x["t12"], reverse=True)
	top_categories.sort(key=lambda x: x["t12"], reverse=True)
	top_categories = top_categories[:8]
	effective_tax_rate = round((tax_total_t12 / inc_12m) * 100.0, 1) if inc_12m > 0 else 0.0

	savings_t12 = round(max(0.0, inc_12m - (needs_t12 + wants_t12 + fixed_t12 + charity_t12)), 2)
	denom = inc_12m if inc_12m > 0 else max(1.0, needs_t12 + wants_t12 + fixed_t12 + charity_t12)
	budget_split = [
		{"label": "Needs (Living & Protection)", "value": round(needs_t12, 2), "monthly": round(needs_t12 / 12.0, 2), "pct": round((needs_t12 / denom) * 100.0, 1), "color": "#2563eb", "target": "~30–50%"},
		{"label": "Wants (Travel, Lifestyle & Gifts)", "value": round(wants_t12, 2), "monthly": round(wants_t12 / 12.0, 2), "pct": round((wants_t12 / denom) * 100.0, 1), "color": "#d97706", "target": "<20–30%"},
		{"label": "Fixed (Taxes, Edu, Loan Int)", "value": round(fixed_t12, 2), "monthly": round(fixed_t12 / 12.0, 2), "pct": round((fixed_t12 / denom) * 100.0, 1), "color": "#7c3aed", "target": "Committed"},
		{"label": "Charity & Giving (Zakaath, Sadaqa)", "value": round(charity_t12, 2), "monthly": round(charity_t12 / 12.0, 2), "pct": round((charity_t12 / denom) * 100.0, 1), "color": "#0d9488", "target": "Giving"},
		{"label": "Savings & Surplus", "value": savings_t12, "monthly": round(savings_t12 / 12.0, 2), "pct": round((savings_t12 / denom) * 100.0, 1), "color": "#16a34a", "target": ">20%"},
	]
	top_increases = []
	top_decreases = []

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

	# 6. Plain-English Explanations & Actionable Advice per Chart
	top_alloc = alloc_list[0] if alloc_list else {"label": "Assets", "pct": 0}
	top_cat = top_categories[0] if top_categories else None
	emp_note = f" Excludes Domestic Help & Maid (Rs {employer_paid_t12:,.0f} T12m — now employer-paid going forward)." if employer_paid_t12 > 0 else ""
	narrative = {
		"net_worth": (
			f"Tracks cumulative Assets minus Liabilities each year. Net Worth is currently Rs {net_worth:,.0f} "
			f"(Assets Rs {total_assets:,.0f}, Liabilities Rs {total_liabilities:,.0f}). "
			+ ("Keep debt growth slower than asset growth so the blue line steadily widens." if debt_to_asset <= 35 else "Prioritize accelerating loan repayment to de-risk your net worth.")
		),
		"income_expense": (
			f"Compares annual inflows vs outflows. Trailing 12m savings rate is {savings_rate_12m:.1f}%"
			+ (f" (Income CAGR {income_cagr:.1f}% vs Expense CAGR {expense_cagr:.1f}% over {cagr_span}y). " if (income_cagr is not None and expense_cagr is not None) else ". ")
			+ (
				"Healthy surplus — automate excess cash into diversified equity/arbitrage STPs."
				if savings_rate_12m >= 25
				else "Aim to lift savings rate above 25% by trimming non-essential discretionary spikes."
			)
		),
		"allocation": (
			f"{top_alloc['label']} makes up {top_alloc['pct']:.1f}% of total assets. "
			+ (
				"Because real estate/gold dominate, route fresh monthly surplus toward financial assets (equity/debt MFs) to improve liquidity & diversification."
				if top_alloc["pct"] >= 60
				else "Allocation is reasonably balanced — rebalance annually if any bucket drifts by >5%."
			)
		),
		"debt": (
			f"Debt-to-Asset ratio is {debt_to_asset:.1f}% (target <30%). "
			+ (
				"Leverage is in the healthy zone. Clear any revolving credit card balances in full each cycle and review loan rates whenever spread exceeds 0.5%."
				if debt_to_asset <= 30
				else "Consider directing bonuses or surplus cash toward the highest-interest non-deductible loan first."
			)
		),
		"split": (
			f"Your income splits across Needs ({budget_split[0]['pct']:.1f}%), Wants ({budget_split[1]['pct']:.1f}%), Fixed ({budget_split[2]['pct']:.1f}%), Charity ({budget_split[3]['pct']:.1f}%), and Savings ({budget_split[4]['pct']:.1f}%). "
			f"Benchmarked against the 50/30/20 framework — immune to category renames.{emp_note}"
		),
		"top_cats": (
			(
				f"Largest controllable monthly spend is {top_cat['category']} at Rs {top_cat['monthly_avg']:,.0f}/mo ({top_cat['pct_of_income']:.1f}% of income). "
				"Focus budgeting effort on the top 3 categories rather than small outliers."
			)
			if top_cat
			else "No discretionary expense categories recorded in the last 12 months."
		),
		"runway": (
			f"Total tiered liquidity covers {runway_months:.1f} months of expenses "
			f"(Bank/Cash: {instant_runway:.1f} mo; optimum Tier 1 target is 1.0–1.5 mo = Rs {opt_cash_low:,.0f}–Rs {opt_cash_high:,.0f}). "
			+ (
				f"You have ~Rs {excess_cash:,.0f} excess idle cash above 1.5 mo that can move into Arbitrage / Liquid MFs."
				if excess_cash >= 25000
				else "Your Bank/Cash balance is right in the optimum zone."
			)
		),
	}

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
			"liquid_cash": tier1_instant,
			"tier2_near_liquid": tier2_near_liquid,
			"tier3_short_term": tier3_short_term,
			"total_liquidity": total_liquidity,
			"instant_runway_months": instant_runway,
			"runway_months": runway_months,
			"opt_cash_low": opt_cash_low,
			"opt_cash_high": opt_cash_high,
			"excess_cash": excess_cash,
			"effective_tax_rate_pct": effective_tax_rate,
			"employer_paid_t12": round(employer_paid_t12, 2),
			"income_cagr_pct": income_cagr,
			"expense_cagr_pct": expense_cagr,
			"cagr_span_years": cagr_span,
		},
		"narrative": {k: v for k, v in narrative.items() if k not in muted_notes},
		"prefs": prefs,
		"annual_series": annual_series,
		"net_worth_series": net_worth_series,
		"allocation": alloc_list,
		"debt_breakdown": debt_list,
		"budget_split": budget_split,
		"top_categories": top_categories,
		"top_increases": top_increases,
		"top_decreases": top_decreases,
		"non_controllable": non_controllable,
	}
