# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Home-page Smart Advisory engine: surfaces prioritized, dismissible,
actionable tax, investment, cash, credit-card, loan, and property alerts
derived strictly from existing family_erp data.
"""

import json
import re

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, today

from family_erp.api.portal_common import (
	is_clearing_account_name as _is_clearing_account_name,
	locked_update_default_json as _locked_update_default_json,
	resolve_portal_company as _resolve_portal_company,
)


def _dismiss_key(company):
	return f"family_advisory_dismissed::{company}"


def _regime_key(company):
	return f"family_advisory_tax_regime::{company}"


def _load_active_dismissals(company):
	raw = frappe.db.get_default(_dismiss_key(company)) or "{}"
	today_s = str(today())
	try:
		data = json.loads(raw)
		if not isinstance(data, dict):
			return {}
		return {k: str(v) for k, v in data.items() if str(v) >= today_s}
	except Exception:
		return {}


def _current_fy(d_obj):
	y = d_obj.year if d_obj.month >= 4 else d_obj.year - 1
	return f"FY {y}-{str(y + 1)[-2:]}", f"{y}-04-01", f"{y + 1}-03-31"


def _add(cards, aid, severity, category, title, message, action_label="", tab="", subtab="", score=50, disclaimer=False, details=None):
	card = {
		"id": aid,
		"severity": severity,  # "high" | "warn" | "info"
		"category": category,
		"title": title,
		"message": message,
		"action_label": action_label,
		"tab": tab,
		"subtab": subtab,
		"score": score,
		"disclaimer": bool(disclaimer),
	}
	if details:
		card["details"] = details
	cards.append(card)


def _tax_new_regime(taxable):
	"""FY 2025-26 / 2026-27 New Regime slab tax + Sec 87A rebate + 4% cess (excl. surcharge)."""
	t = max(0.0, flt(taxable))
	if t <= 1200000.0:
		return 0.0
	slabs = [
		(400000.0, 0.0),
		(800000.0, 0.05),
		(1200000.0, 0.10),
		(1600000.0, 0.15),
		(2000000.0, 0.20),
		(2400000.0, 0.25),
		(float("inf"), 0.30),
	]
	tax = 0.0
	prev = 0.0
	for cap, rate in slabs:
		if t <= prev:
			break
		tax += (min(t, cap) - prev) * rate
		prev = cap
	# Marginal relief just above 12L
	tax = min(tax, t - 1200000.0)
	return round(tax * 1.04, 2)


def _tax_old_regime(taxable):
	"""Old Regime (<60 yrs) slab tax + Sec 87A rebate + 4% cess (excl. surcharge)."""
	t = max(0.0, flt(taxable))
	if t <= 500000.0:
		return 0.0
	slabs = [
		(250000.0, 0.0),
		(500000.0, 0.05),
		(1000000.0, 0.20),
		(float("inf"), 0.30),
	]
	tax = 0.0
	prev = 0.0
	for cap, rate in slabs:
		if t <= prev:
			break
		tax += (min(t, cap) - prev) * rate
		prev = cap
	return round(tax * 1.04, 2)


def _compute_regime_advice(tp):
	"""Compare New vs Old Regime tax on FY income & claimed deductions from get_indian_tax_pack()."""
	gross_income = flt(tp.get("total_income"))
	if gross_income <= 0:
		return None
	deductions = flt(tp.get("total_deductions_eligible"))
	std_new = 75000.0
	std_old = 50000.0
	taxable_new = max(0.0, gross_income - std_new)
	taxable_old = max(0.0, gross_income - std_old - deductions)
	tax_new = _tax_new_regime(taxable_new)
	tax_old = _tax_old_regime(taxable_old)
	diff = round(tax_old - tax_new, 2)
	if abs(diff) < 500:
		winner = "Tie"
	elif tax_new < tax_old:
		winner = "New"
	else:
		winner = "Old"
	# Estimate extra deductions needed for Old Regime to match New Regime
	extra_needed = 0.0
	if winner == "New" and tax_old > tax_new:
		lo, hi = 0.0, taxable_old
		for _ in range(40):
			mid = (lo + hi) / 2.0
			if _tax_old_regime(taxable_old - mid) > tax_new:
				lo = mid
			else:
				hi = mid
		extra_needed = round(hi, 0)
	return {
		"gross_income": round(gross_income, 2),
		"deductions_old": round(deductions, 2),
		"tax_new": tax_new,
		"tax_old": tax_old,
		"savings": round(abs(diff), 2),
		"recommended": winner,
		"extra_deductions_for_old": extra_needed,
	}


def _classify_overdue_rules(rule_rows, today_d, stale_days=40):
	"""Pure helper returning overdue statement rules `(name, last_date_str, days_ago)` sorted worst-first."""
	holdings_keys = {"cams_cas", "groww_tchs", "dp_holding"}
	overdue = []
	for r in rule_rows or []:
		if not isinstance(r, dict):
			continue
		if str(r.get("parser_key") or "").strip().lower() in holdings_keys:
			continue
		raw_last = r.get("last_rx")
		if not raw_last:
			continue
		try:
			last_d = getdate(raw_last)
		except Exception:
			continue
		days_ago = (today_d - last_d).days
		if days_ago > stale_days:
			overdue.append((str(r.get("name") or ""), str(last_d), days_ago))
	overdue.sort(key=lambda x: -x[2])
	return overdue


def _is_non_equity_mf(name):
	low = str(name or "").strip().lower()
	return any(
		k in low
		for k in (
			"arbitrage", "arbfd", "ar f", "liquid", "overnight", "short term", "stf",
			"sdf", "debt", "gilt", "money market", "ultra short", "low duration",
			"gold", "g etf", "fof", "conservative", "savings fund",
		)
	)


DEFAULT_ADVISORY_SETTINGS = {
	"op_min_months": 1.0,
	"op_target_months": 2.0,
	"op_max_months": 2.5,
	"emergency_months": 6.0,
	"lag_1y_pct": 5.0,
	"lag_3y_pct": 3.0,
	"drawdown_pct": 25.0,
	"runup_1y_pct": 80.0,
}


def _settings_key(company):
	return f"family_advisory_settings::{company}"


def _clamp_advisory_settings(raw):
	src = raw if isinstance(raw, dict) else {}
	def _num(k, lo, hi):
		v = flt(src.get(k, DEFAULT_ADVISORY_SETTINGS[k]))
		return round(max(lo, min(hi, v)), 2)
	op_min = _num("op_min_months", 0.5, 6.0)
	op_target = max(op_min, _num("op_target_months", 0.5, 12.0))
	op_max = max(op_target, _num("op_max_months", 1.0, 18.0))
	return {
		"op_min_months": op_min,
		"op_target_months": op_target,
		"op_max_months": op_max,
		"emergency_months": _num("emergency_months", 1.0, 24.0),
		"lag_1y_pct": _num("lag_1y_pct", 1.0, 50.0),
		"lag_3y_pct": _num("lag_3y_pct", 0.5, 30.0),
		"drawdown_pct": _num("drawdown_pct", 10.0, 80.0),
		"runup_1y_pct": _num("runup_1y_pct", 25.0, 500.0),
	}


def _load_advisory_settings(company):
	raw = frappe.db.get_default(_settings_key(company)) or "{}"
	try:
		return _clamp_advisory_settings(json.loads(raw))
	except Exception:
		return dict(DEFAULT_ADVISORY_SETTINGS)


def _is_regular_mf_plan(name):
	s = str(name or "").strip().lower()
	if not s or "direct" in s or re.search(r"\bdir\b|\bdp\b|\bd-grow", s):
		return False
	return bool(re.search(r"\bregular\b|\breg\b", s))


def _evaluate_cash_position(total_bank, liquid_mf_val, avg_monthly_exp, cc_owed=0.0, cfg=None):
	"""Pure helper returning optimal savings-bank & emergency-fund status metrics (net of CC dues)."""
	s = _clamp_advisory_settings(cfg)
	gross_bank = round(flt(total_bank), 2)
	cc = max(0.0, flt(cc_owed))
	bank = round(gross_bank - cc, 2)
	lmf = max(0.0, flt(liquid_mf_val))
	mexp = max(0.0, flt(avg_monthly_exp))
	if mexp <= 0:
		return None
	op_min = round(mexp * s["op_min_months"], 0)
	op_target = round(mexp * s["op_target_months"], 0)
	op_max = round(mexp * s["op_max_months"], 0)
	em_target = round(mexp * s["emergency_months"], 0)
	em_total = round(bank + lmf, 2)
	bank_months = round(bank / mexp, 1)
	em_months = round(em_total / mexp, 1)
	excess_bank = round(max(0.0, bank - op_target), 0) if bank > op_max else 0.0
	bank_shortfall = round(max(0.0, op_min - bank), 0) if bank < op_min else 0.0
	em_shortfall = round(max(0.0, em_target - em_total), 0) if em_total < em_target else 0.0
	return {
		"gross_bank": round(gross_bank, 2),
		"cc_owed": round(cc, 2),
		"bank": bank,
		"liquid_mf": round(lmf, 2),
		"emergency_total": em_total,
		"avg_monthly_exp": round(mexp, 2),
		"op_min": op_min,
		"op_target": op_target,
		"op_max": op_max,
		"em_target": em_target,
		"bank_months": bank_months,
		"em_months": em_months,
		"excess_bank": excess_bank,
		"bank_shortfall": bank_shortfall,
		"em_shortfall": em_shortfall,
		"est_annual_upside": round(excess_bank * 0.035, 0) if excess_bank > 0 else 0.0,
		"cfg": s,
	}


def _compute_forward_30d_cashflow(company, t_d):
	"""Estimate next 30-day Bank inflows/outflows from active Family Recurring Rules & Leases."""
	end_d = add_days(t_d, 30)
	inflow = 0.0
	outflow = 0.0
	try:
		if frappe.db.exists("DocType", "Family Recurring Rule"):
			rules = frappe.get_all(
				"Family Recurring Rule",
				filters={"company": company, "is_active": 1, "next_run_date": ["between", [str(t_d), str(end_d)]]},
				fields=["tx_type", "amount", "from_account", "to_account"],
			)
			for r in rules:
				amt = flt(r.amount)
				if amt <= 0:
					continue
				fr_l = str(r.from_account or "").lower()
				to_l = str(r.to_account or "").lower()
				if r.tx_type == "Income" and to_l.startswith("bank -"):
					inflow += amt
				elif r.tx_type == "Transfer":
					if to_l.startswith("bank -") and not fr_l.startswith("bank -"):
						inflow += amt
					elif fr_l.startswith("bank -") and not to_l.startswith("bank -"):
						outflow += amt
				elif r.tx_type == "Expense" and fr_l.startswith("bank -"):
					outflow += amt
	except Exception:
		pass
	try:
		if frappe.db.exists("DocType", "Lease Agreement"):
			leases = frappe.get_all(
				"Lease Agreement",
				filters={"owner_company": company, "status": "Active"},
				fields=["monthly_rent"],
			)
			inflow += sum(flt(l.monthly_rent) for l in leases if flt(l.monthly_rent) > 0)
	except Exception:
		pass
	return {"inflow": round(inflow, 2), "outflow": round(outflow, 2), "net": round(inflow - outflow, 2)}


def _estimate_equity_sell_plan(holding, exempt_remaining, today_dt, fy_end_dt):
	"""Return LTCG/STCG tax impact, tax-free units to sell, and recommended sell date for a holding."""
	import math

	cost = flt(holding.get("cost_basis"))
	mval = flt(holding.get("current_value"))
	units = flt(holding.get("units"))
	is_stock = str(holding.get("asset_class") or "") == "Stocks"
	if cost <= 0 or mval <= cost or units <= 0:
		return None

	gain = round(mval - cost, 2)
	gain_per_unit = gain / units
	rem = max(0.0, flt(exempt_remaining))
	p_raw = holding.get("purchase_date")
	p_dt = None
	if p_raw:
		try:
			p_dt = getdate(p_raw)
		except Exception:
			p_dt = None

	if p_dt:
		days_held = (today_dt - p_dt).days
		ltcg_date = add_days(p_dt, 366)
		is_ltcg = days_held > 365
	else:
		days_held = None
		ltcg_date = None
		is_ltcg = None

	if is_ltcg is True:
		# Already LTCG-eligible: compute max units that fit inside remaining ₹1.25L exemption
		if is_stock:
			tf_units = min(int(math.floor(units)), int(math.floor(rem / gain_per_unit))) if gain_per_unit > 0 else 0
		else:
			tf_units = min(units, round(math.floor((rem / gain_per_unit) * 1000.0) / 1000.0, 3)) if gain_per_unit > 0 else 0.0
		taxable_all = max(0.0, gain - rem)
		tax_all = round(taxable_all * 0.125, 0)
		sell_date_label = f"by {fy_end_dt.strftime('%d %b %Y')}"
		if tf_units >= (int(units) if is_stock else round(units - 0.001, 3)):
			unit_str = f"Sell {int(tf_units) if is_stock else f'{tf_units:.3f}'} units (₹0 tax) · {sell_date_label}"
		elif tf_units > 0:
			unit_str = f"Sell {int(tf_units) if is_stock else f'{tf_units:.3f}'} units tax-free · {sell_date_label}"
		else:
			unit_str = f"Hold or wait till next FY ({add_days(fy_end_dt, 1).strftime('%d %b %Y')})"
		tax_str = f"LTCG +₹{gain:,.0f} (₹{tax_all:,.0f} tax if all)"
		return {
			"status": "LTCG",
			"gain": gain,
			"tax_if_all": tax_all,
			"tax_free_units": tf_units,
			"tax_free_gain": round(tf_units * gain_per_unit, 2),
			"sell_date": str(today_dt),
			"fy_end": str(fy_end_dt),
			"tax_str": tax_str,
			"plan_str": unit_str,
		}

	if is_ltcg is False and ltcg_date:
		stcg_tax = round(gain * 0.20, 0)
		ltcg_tax_later = round(max(0.0, gain - rem) * 0.125, 0)
		save_amt = max(0.0, stcg_tax - ltcg_tax_later)
		return {
			"status": "STCG",
			"gain": gain,
			"tax_if_all": stcg_tax,
			"tax_free_units": 0,
			"tax_free_gain": 0.0,
			"sell_date": str(ltcg_date),
			"fy_end": str(fy_end_dt),
			"tax_str": f"STCG +₹{gain:,.0f} (₹{stcg_tax:,.0f} tax now)",
			"plan_str": f"Wait till {ltcg_date.strftime('%d %b %Y')} (saves ~₹{save_amt:,.0f})",
		}

	# Unknown purchase date: provide conservative estimate assuming LTCG >12 mo if verified
	if is_stock:
		tf_units = min(int(math.floor(units)), int(math.floor(rem / gain_per_unit))) if gain_per_unit > 0 else 0
	else:
		tf_units = min(units, round(math.floor((rem / gain_per_unit) * 1000.0) / 1000.0, 3)) if gain_per_unit > 0 else 0.0
	tax_all = round(max(0.0, gain - rem) * 0.125, 0)
	return {
		"status": "UNKNOWN",
		"gain": gain,
		"tax_if_all": tax_all,
		"tax_free_units": tf_units,
		"tax_free_gain": round(tf_units * gain_per_unit, 2),
		"sell_date": "",
		"fy_end": str(fy_end_dt),
		"tax_str": f"Gain +₹{gain:,.0f} (~₹{tax_all:,.0f} LTCG if >12m)",
		"plan_str": f"Verify >12m · up to {int(tf_units) if is_stock else f'{tf_units:.3f}'} u tax-free",
	}


def _add_portfolio_perf_advisories(cards, company, holdings, cfg=None):
	"""Add Nifty 50 benchmark, 200-DMA/52W drawdown, sharp run-up, Regular-plan & overlap cards from cached perf."""
	s = _clamp_advisory_settings(cfg)
	raw_cache = frappe.db.get_default(f"family_holdings_perf::{company}") or ""
	if not raw_cache:
		return
	try:
		cached = json.loads(raw_cache)
		mbk = (cached or {}).get("market_by_key") or {}
	except Exception:
		return
	if not isinstance(mbk, dict) or not mbk:
		return

	bm = mbk.get("bm:^NSEI") or {}
	bm_1y = bm.get("y1_pct")
	bm_3y_cagr = bm.get("y3_cagr_pct")

	laggards = []
	drawdowns = []
	runups = []
	regular_mfs = []
	by_isin_holders = {}

	for h in holdings:
		if not isinstance(h, dict):
			continue
		isin = str(h.get("isin") or "").strip().upper()
		holder = str(h.get("holder") or "").strip()
		mval = flt(h.get("current_value"))
		name = str(h.get("name") or isin or "Holding").strip()
		cls = str(h.get("asset_class") or "")
		if isin and holder and mval > 0 and cls == "Mutual Fund":
			by_isin_holders.setdefault(isin, {"name": name, "holders": set(), "val": 0.0})
			by_isin_holders[isin]["holders"].add(holder)
			by_isin_holders[isin]["val"] += mval
		if cls == "Mutual Fund" and mval >= 1000 and _is_regular_mf_plan(name):
			regular_mfs.append((name, holder, mval))

		# Respect explicit corporate-action / demerger override set on holding
		if str(h.get("perf_exclude_reason") or "").strip():
			continue

		code = str(h.get("scheme_code") or "").strip()
		ticker = str(h.get("ticker") or "").strip().upper()
		mkey = f"mf:{code}" if code.isdigit() else (f"st:{ticker}" if ticker else "")
		pf = mbk.get(mkey) or {}
		if not pf or mval < 1000:
			continue

		is_eq_like = (cls == "Stocks") or (cls == "Mutual Fund" and not _is_non_equity_mf(name))
		# 1. Persistent underperformer vs Nifty 50 (lagging on BOTH 1Y and 3Y CAGR)
		if is_eq_like and bm_1y is not None and bm_3y_cagr is not None:
			h1 = pf.get("y1_pct")
			h3c = pf.get("y3_cagr_pct")
			if h1 is not None and h3c is not None:
				lag1 = flt(bm_1y) - flt(h1)
				lag3 = flt(bm_3y_cagr) - flt(h3c)
				if lag1 >= s["lag_1y_pct"] and lag3 >= s["lag_3y_pct"]:
					laggards.append((lag1 + lag3, name, holder, cls, ticker, mval, flt(h1), flt(h3c)))

		# 2. Deep 52W drawdown & below 200-DMA (stocks)
		if cls == "Stocks":
			dd = pf.get("drawdown_52w_pct")
			dma = pf.get("below_dma200_pct")
			if dd is not None and flt(dd) <= -s["drawdown_pct"] and dma is not None and flt(dma) < 0:
				drawdowns.append((abs(flt(dd)), name, holder, ticker, mval, flt(dd), flt(dma)))
			# 3. Sharp 1Y run-up (partial profit-booking / rebalance watchlist)
			y1 = pf.get("y1_pct")
			if y1 is not None and flt(y1) >= s["runup_1y_pct"] and mval >= 10000:
				runups.append((flt(y1), name, holder, ticker, mval, flt(y1), pf.get("y3_cagr_pct"), h))

	if regular_mfs:
		tot_reg = round(sum(x[2] for x in regular_mfs), 2)
		est_fee = round(tot_reg * 0.0075, 0)
		_add(
			cards,
			"mf_regular_plans",
			"warn",
			"Fees",
			f"{len(regular_mfs)} Regular MF plan(s) costing extra fees (₹{tot_reg:,.0f})",
			f"Switching to Direct plans typically saves ~0.5–1% expense ratio (~₹{est_fee:,.0f}/yr on ₹{tot_reg:,.0f}). Check exit load & tax before switching.",
			action_label="Open Holdings",
			tab="accounts",
			subtab="accounts-holdings",
			score=75,
			disclaimer=True,
			details={
				"columns": ["Fund", "Investor", "Value", "Plan", "Est. Fee Drag"],
				"rows": [
					{"name": x[0], "holder": x[1] or "—", "value": round(x[2], 2), "c1": "Regular", "c1_num": -1, "c2": f"~₹{x[2] * 0.0075:,.0f}/yr", "c2_num": None}
					for x in regular_mfs
				],
				"total_value": tot_reg,
				"guide": "Direct mutual fund plans have no distributor commission and generally outperform identical Regular plans over time.",
			},
		)

	if laggards:
		laggards.sort(key=lambda x: -x[0])
		tot_lag_val = round(sum(x[5] for x in laggards), 2)
		has_tmpv = any(x[4] == "TMPV.NS" for x in laggards)
		mf_cnt = sum(1 for x in laggards if x[3] == "Mutual Fund")
		st_cnt = sum(1 for x in laggards if x[3] == "Stocks")
		scope_lbl = "stocks" if (st_cnt and not mf_cnt) else ("mutual funds" if (mf_cnt and not st_cnt) else "holdings")
		rows = [
			{
				"name": x[1],
				"holder": x[2] or "—",
				"value": round(x[5], 2),
				"c1": f"{x[6]:+.1f}%",
				"c1_num": x[6],
				"c2": f"{x[7]:+.1f}%",
				"c2_num": x[7],
			}
			for x in laggards
		]
		_add(
			cards,
			f"perf_laggards_{len(laggards)}",
			"warn",
			"Watchlist",
			f"{len(laggards)} {scope_lbl} lagging Nifty 50 (total ₹{tot_lag_val:,.0f})",
			f"All {len(laggards)} trailed Nifty 50 (1Y {flt(bm_1y):+.1f}%, 3Y CAGR {flt(bm_3y_cagr):+.1f}%) over both 1-year and 3-year periods. Click View details for the full list.",
			action_label="Open Holdings",
			tab="accounts",
			subtab="accounts-holdings",
			score=79,
			disclaimer=True,
			details={
				"columns": ["Holding", "Investor", "Value", "1Y Return", "3Y CAGR"],
				"rows": rows,
				"total_value": tot_lag_val,
				"guide": (
					"Nifty 50 is the market benchmark. Only equity holdings lagging it by >5% over 1Y AND >3%/yr over 3Y are flagged, "
					"so temporary dips are ignored. Before switching/selling, review company fundamentals, exit load (if MF), and STCG/LTCG tax."
				),
				"note": (
					"Note: TMPV.NS (TATA MOTORS) historical drop includes the late-2025 commercial vehicle demerger (TMCV.NS split off separately)."
					if has_tmpv else ""
				),
			},
		)

	if drawdowns:
		drawdowns.sort(key=lambda x: -x[0])
		tot_dd_val = round(sum(x[4] for x in drawdowns), 2)
		has_tmpv = any(x[3] == "TMPV.NS" for x in drawdowns)
		rows = [
			{
				"name": x[1],
				"holder": x[2] or "—",
				"value": round(x[4], 2),
				"c1": f"{x[5]:.0f}%",
				"c1_num": x[5],
				"c2": f"{x[6]:.0f}%",
				"c2_num": x[6],
			}
			for x in drawdowns
		]
		_add(
			cards,
			"stocks_52w_drawdown",
			"warn",
			"Watchlist",
			f"{len(drawdowns)} stock(s) down >25% from 52W high (total ₹{tot_dd_val:,.0f})",
			"Trading well below their 12-month peak and 200-day average. Click View details to review each stock and your options.",
			action_label="Review Stocks",
			tab="accounts",
			subtab="accounts-holdings",
			score=73,
			disclaimer=True,
			details={
				"columns": ["Stock", "Investor", "Value", "Off 52W High", "vs 200-DMA"],
				"rows": rows,
				"total_value": tot_dd_val,
				"guide": (
					"52W High = highest price in the last 12 months. 200-DMA = average closing price over ~10 months (below it signals a downtrend). "
					"Options: Hold (if business is intact), Average down (add only with high conviction), or Tax-loss harvest (sell before 31 Mar to offset gains once buy price is set)."
				),
				"note": (
					"Note: TMPV.NS (TATA MOTORS) looks artificially down due to the demerger of its commercial vehicles business (TMCV.NS)."
					if has_tmpv else ""
				),
			},
		)

	if runups:
		runups.sort(key=lambda x: -x[0])
		tot_ru_val = round(sum(x[4] for x in runups), 2)
		today_dt = getdate(today())
		fy_end_yr = today_dt.year + 1 if today_dt.month >= 4 else today_dt.year
		fy_end_dt = getdate(f"{fy_end_yr}-03-31")
		rows = []
		for x in runups:
			h_obj = x[7]
			plan = _estimate_equity_sell_plan(h_obj, 125000.0, today_dt, fy_end_dt)
			c1_val = plan["tax_str"] if plan else f"{x[5]:+.1f}%"
			c2_val = plan["plan_str"] if plan else (f"{flt(x[6]):+.1f}%" if x[6] is not None else "—")
			rows.append({
				"name": x[1],
				"holder": x[2] or "—",
				"value": round(x[4], 2),
				"c1": c1_val,
				"c1_num": plan["tax_if_all"] if plan else x[5],
				"c2": c2_val,
				"c2_num": plan["tax_free_units"] if plan else (flt(x[6]) if x[6] is not None else None),
			})
		_add(
			cards,
			"stocks_rebalance_runup",
			"info",
			"Rebalance",
			f"{len(runups)} sharp winner(s) up >80% in 1Y (total ₹{tot_ru_val:,.0f})",
			"Strong rallies can overweight a single stock. Review LTCG/STCG tax impact, tax-free units, and best sell date before trimming.",
			action_label="Review Stocks",
			tab="accounts",
			subtab="accounts-holdings",
			score=57,
			disclaimer=True,
			details={
				"columns": ["Stock", "Investor", "Value", "Gain / Tax", "Sell Plan (Units & Date)"],
				"rows": rows,
				"total_value": tot_ru_val,
				"guide": "Each PAN gets ₹1.25L tax-free Equity LTCG u/s 112A per FY (12.5% above that). STCG (<12m) is taxed at 20%, so waiting past 12 months saves tax.",
			},
		)

	overlaps = [v for v in by_isin_holders.values() if len(v["holders"]) >= 2 and v["val"] >= 50000]
	if overlaps:
		overlaps.sort(key=lambda x: -x["val"])
		tot_ov_val = round(sum(v["val"] for v in overlaps), 2)
		rows = [
			{
				"name": v["name"],
				"holder": ", ".join(sorted(v["holders"])),
				"value": round(v["val"], 2),
				"c1": f"{len(v['holders'])} members",
				"c1_num": None,
				"c2": "",
				"c2_num": None,
			}
			for v in overlaps
		]
		_add(
			cards,
			"mf_household_overlap",
			"info",
			"Portfolio",
			f"{len(overlaps)} mutual fund(s) held across multiple members (₹{tot_ov_val:,.0f})",
			"Combined household exposure is concentrated in the same scheme(s). Expand details to see the breakdown.",
			action_label="Open Holdings",
			tab="accounts",
			subtab="accounts-holdings",
			score=40,
			details={
				"columns": ["Fund", "Members", "Combined Value", "Overlap", ""],
				"rows": rows,
				"total_value": tot_ov_val,
				"guide": "Holding the same fund across family accounts is fine intentionally (e.g., separate PAN LTCG limits), just watch combined AMC/fund exposure.",
			},
		)


def get_home_advisories_for_company(company, tax_regime=None, can_write=False):
	"""Internal company-scoped Smart Advisory evaluator (used by API endpoint and weekly digest)."""
	t_d = getdate(today())
	fy_label, _fy_start, _fy_end = _current_fy(t_d)
	is_q4 = t_d.month in (1, 2, 3)

	saved_regime = (frappe.db.get_default(_regime_key(company)) or "New").strip().title()
	regime = str(tax_regime or saved_regime or "New").strip().title()
	if regime not in ("New", "Old"):
		regime = "New"

	dismissed = _load_active_dismissals(company)
	adv_cfg = _load_advisory_settings(company)
	cards = []

	# 1. Holdings, Concentration, Cost-Basis, Tax-Loss & Debt-vs-Arbitrage checks
	try:
		holdings = json.loads(frappe.db.get_default(f"family_holdings::{company}") or "[]")
		if not isinstance(holdings, list):
			holdings = []
	except Exception:
		holdings = []

	if holdings:
		# 1a. Missing cost basis
		missing_cost = [h for h in holdings if isinstance(h, dict) and flt(h.get("cost_basis")) <= 0]
		if missing_cost:
			_add(
				cards,
				"holdings_missing_cost",
				"info",
				"Portfolio",
				f"{len(missing_cost)} holding(s) missing cost basis",
				"Upload Groww's Holdings Excel or edit rows to unlock accurate unrealized gain, tax-loss harvesting, and XIRR.",
				action_label="Open Holdings",
				tab="accounts",
				subtab="accounts-holdings",
				score=42,
			)

		# 1b. Tax-loss harvesting opportunities
		loss_rows = [
			h for h in holdings
			if isinstance(h, dict) and flt(h.get("cost_basis")) > 0 and flt(h.get("current_value")) < flt(h.get("cost_basis"))
		]
		if loss_rows:
			tot_loss = round(sum(flt(h.get("cost_basis")) - flt(h.get("current_value")) for h in loss_rows), 2)
			if tot_loss >= 1000:
				tl_rows = sorted(
					[
						{
							"name": str(h.get("name") or h.get("isin") or "Holding"),
							"holder": str(h.get("holder") or "—"),
							"value": round(flt(h.get("current_value")), 2),
							"c1": f"-₹{(flt(h.get('cost_basis')) - flt(h.get('current_value'))):,.0f}",
							"c1_num": flt(h.get("current_value")) - flt(h.get("cost_basis")),
							"c2": f"{((flt(h.get('current_value')) - flt(h.get('cost_basis'))) / flt(h.get('cost_basis')) * 100.0):.1f}%",
							"c2_num": round(((flt(h.get("current_value")) - flt(h.get("cost_basis"))) / flt(h.get("cost_basis"))) * 100.0, 2),
						}
						for h in loss_rows
					],
					key=lambda r: r["c1_num"],
				)
				_add(
					cards,
					f"tax_loss_harvest_{fy_label}",
					"warn" if is_q4 else "info",
					"Tax",
					f"Tax-loss harvesting: ₹{tot_loss:,.0f} unrealized loss",
					f"{len(loss_rows)} holding(s) trade below cost basis. Harvesting before 31 Mar can offset realized capital gains.",
					action_label="Review Holdings",
					tab="accounts",
					subtab="accounts-holdings",
					score=86 if is_q4 else 62,
					disclaimer=True,
					details={
						"columns": ["Holding", "Investor", "Current Value", "Loss ₹", "Loss %"],
						"rows": tl_rows,
						"total_value": round(sum(r["value"] for r in tl_rows), 2),
						"guide": "Selling losing holdings before 31 March books a loss that can offset realized capital gains in the same FY (STCL offsets STCG/LTCG; LTCL offsets LTCG).",
					},
				)

		# 1c. Single-stock concentration per holder
		stocks_by_inst = {}
		for h in holdings:
			if isinstance(h, dict) and h.get("asset_class") == "Stocks" and flt(h.get("current_value")) > 0:
				inst = str(h.get("institution") or "Stocks").strip()
				stocks_by_inst.setdefault(inst, []).append(h)
		for inst, s_list in stocks_by_inst.items():
			tot_s = sum(flt(x.get("current_value")) for x in s_list)
			if len(s_list) >= 3 and tot_s >= 50000:
				top = max(s_list, key=lambda x: flt(x.get("current_value")))
				pct = (flt(top.get("current_value")) / tot_s) * 100.0
				if pct >= 35.0:
					_add(
						cards,
						f"stock_conc_{inst}_{top.get('isin') or top.get('name')}",
						"warn",
						"Portfolio",
						f"High concentration: {top.get('name')} ({pct:.0f}%)",
						f"{top.get('name')} (₹{flt(top.get('current_value')):,.0f}) makes up {pct:.0f}% of {inst} stocks (₹{tot_s:,.0f}). Consider rebalancing if unintended.",
						action_label="View Holdings",
						tab="accounts",
						subtab="accounts-holdings",
						score=68,
					)

		# 1d. Specified Debt MF vs Arbitrage tax note
		debt_mfs = [
			h for h in holdings
			if isinstance(h, dict)
			and h.get("asset_class") == "Mutual Fund"
			and any(k in str(h.get("name") or "").lower() for k in ("short term", "stf", "sdf", "debt", "liquid", "overnight"))
		]
		if debt_mfs:
			debt_val = round(sum(flt(h.get("current_value")) for h in debt_mfs), 2)
			if debt_val >= 100000:
				_add(
					cards,
					"debt_vs_arbitrage_tip",
					"info",
					"Tax",
					f"₹{debt_val:,.0f} in Debt/STF Mutual Funds",
					"Post-Apr-2023 Debt MF gains are taxed at slab rate, whereas Arbitrage funds (held >12 mo) qualify for equity LTCG rates (12.5% above ₹1.25L).",
					action_label="Compare MFs",
					tab="accounts",
					subtab="accounts-holdings",
					score=55,
					disclaimer=True,
				)

		# 1e. Performance watchlist vs Nifty 50 + 200-DMA drawdown + sharp run-up + overlap
		try:
			_add_portfolio_perf_advisories(cards, company, holdings, cfg=adv_cfg)
		except Exception:
			frappe.logger("family_erp").warning(f"Advisory perf check failed: {frappe.get_traceback()}")

	# 2. Sec 112A ₹1.25L Equity LTCG Exemption Headroom (per PAN / holder)
	try:
		from family_erp.api.wealth_alerts import _fy_for_date, compute_fifo_gains

		raw_lots = json.loads(frappe.db.get_default(f"family_investment_lots::{company}") or "[]")
		if not isinstance(raw_lots, list):
			raw_lots = []
		holders = sorted({str(l.get("holder") or "").strip() for l in raw_lots if isinstance(l, dict) and str(l.get("holder") or "").strip()})
		# Discover additional holders dynamically from Family Group members & holding institutions
		known_member_names = []
		try:
			from family_erp.utils.family_group import get_family_group_for_company

			fg = get_family_group_for_company(company)
			if fg:
				for mb in (fg.members or []):
					if mb.status == "Active" and (mb.display_name or "").strip():
						first_tok = mb.display_name.strip().split()[0]
						if first_tok and first_tok not in known_member_names:
							known_member_names.append(first_tok)
		except Exception:
			pass
		for h in holdings:
			inst = str(h.get("institution") or "")
			m_paren = re.search(r"\(([^)]+)\)", inst)
			if m_paren:
				nm = m_paren.group(1).strip()
				if nm and nm not in holders:
					holders.append(nm)
			for nm in known_member_names:
				if nm.lower() in inst.lower() and nm not in holders:
					holders.append(nm)
		holders = sorted(set(holders))
		EXEMPTION = 125000.0
		for holder in holders:
			h_lots = [
				l for l in raw_lots
				if isinstance(l, dict)
				and str(l.get("holder") or "").strip().lower() == holder.lower()
				and "debt" not in str(l.get("notes") or "").lower()
				and "overnight" not in str(l.get("symbol") or "").lower()
				and "short term" not in str(l.get("symbol") or "").lower()
			]
			eq_ltcg = flt(compute_fifo_gains(h_lots, fy_filter=fy_label).get("ltcg")) if h_lots else 0.0
			rem = max(0.0, round(EXEMPTION - eq_ltcg, 2))
			if rem >= 10000:
				today_dt = getdate(today())
				fy_end_yr = today_dt.year + 1 if today_dt.month >= 4 else today_dt.year
				fy_end_dt = getdate(f"{fy_end_yr}-03-31")
				# Build concrete harvest plan across this holder's profitable equity holdings
				eq_candidates = []
				for hh in holdings:
					if not isinstance(hh, dict):
						continue
					cls_h = str(hh.get("asset_class") or "")
					nm_h = str(hh.get("name") or "")
					if cls_h != "Stocks" and not (cls_h == "Mutual Fund" and not _is_non_equity_mf(nm_h)):
						continue
					h_holder = str(hh.get("holder") or hh.get("institution") or "")
					if holder.lower() not in h_holder.lower():
						continue
					pl = _estimate_equity_sell_plan(hh, rem, today_dt, fy_end_dt)
					if pl and pl["gain"] >= 1000:
						eq_candidates.append((pl["gain"], nm_h, flt(hh.get("current_value")), pl, hh))
				eq_candidates.sort(key=lambda x: -x[0])
				rem_cursor = rem
				plan_rows = []
				total_harvest_val = 0.0
				for _g, nm_h, mv_h, pl, hh in eq_candidates[:8]:
					eff_pl = _estimate_equity_sell_plan(hh, rem_cursor, today_dt, fy_end_dt) if pl["status"] != "STCG" else pl
					if not eff_pl:
						continue
					if eff_pl["status"] == "LTCG" and eff_pl["tax_free_gain"] > 0:
						rem_cursor = max(0.0, round(rem_cursor - eff_pl["tax_free_gain"], 2))
					total_harvest_val += mv_h
					plan_rows.append({
						"name": nm_h,
						"holder": holder,
						"value": round(mv_h, 2),
						"c1": eff_pl["tax_str"],
						"c1_num": eff_pl["tax_if_all"],
						"c2": eff_pl["plan_str"],
						"c2_num": eff_pl["tax_free_units"],
					})
				details_payload = (
					{
						"columns": ["Holding", "Investor", "Value", "Gain / Tax", "Sell Plan (Units & Date)"],
						"rows": plan_rows,
						"total_value": round(total_harvest_val, 2),
						"guide": (
							f"Suggested harvest uses {holder}'s remaining ₹{rem:,.0f} Sec 112A exemption sequentially across top gainers. "
							f"LTCG-eligible lots should be sold & rebought on or before {fy_end_dt.strftime('%d %b %Y')} (wait past 12 months for STCG lots)."
						),
					}
					if plan_rows
					else None
				)
				_add(
					cards,
					f"ltcg_112a_{fy_label}_{holder.lower()}",
					"warn" if is_q4 else "info",
					"Tax",
					f"{holder}: ₹{rem:,.0f} of ₹1.25L LTCG exemption left ({fy_label})",
					f"Each PAN gets ₹1.25L tax-free Equity LTCG u/s 112A. Used in {fy_label}: ₹{eq_ltcg:,.0f}. Harvest & rebuy eligible >12-mo equity/MF lots before {fy_end_dt.strftime('%d %b %Y')}.",
					action_label="View Harvest Plan" if plan_rows else "View Lots",
					tab="accounts",
					subtab="accounts-holdings",
					score=90 if is_q4 else 72,
					disclaimer=True,
					details=details_payload,
				)
	except Exception:
		frappe.logger("family_erp").warning(f"Advisory LTCG check failed: {frappe.get_traceback()}")

	# 3. Tax Regime Comparison (New vs Old) + Section 80C / 80D / 80CCD(1B) Headroom
	try:
		from family_erp.api.strategic import get_indian_tax_pack

		prev_fd_co = frappe.form_dict.get("company")
		try:
			if company:
				frappe.form_dict["company"] = company
			tp = get_indian_tax_pack(fy=fy_label)
		finally:
			if prev_fd_co is None:
				frappe.form_dict.pop("company", None)
			else:
				frappe.form_dict["company"] = prev_fd_co
		if tp and tp.get("ok"):
			reg_cmp = _compute_regime_advice(tp)
			if reg_cmp:
				rec = reg_cmp["recommended"]
				reg_details = {
					"columns": ["Metric", "Regime", "Amount", "Note", ""],
					"rows": [
						{"name": "Estimated FY Gross Income", "holder": "Both", "value": round(reg_cmp["gross_income"], 2), "c1": fy_label, "c1_num": None, "c2": "", "c2_num": None},
						{"name": "Deductions Claimed (80C/80D/etc.)", "holder": "Old", "value": round(reg_cmp["deductions_old"], 2), "c1": "Not in New", "c1_num": None, "c2": "", "c2_num": None},
						{"name": "Estimated Tax (New Regime)", "holder": "New", "value": round(reg_cmp["tax_new"], 2), "c1": "Best" if rec == "New" else "", "c1_num": 1 if rec == "New" else None, "c2": "", "c2_num": None},
						{"name": "Estimated Tax (Old Regime)", "holder": "Old", "value": round(reg_cmp["tax_old"], 2), "c1": "Best" if rec == "Old" else "", "c1_num": 1 if rec == "Old" else None, "c2": "", "c2_num": None},
					],
					"guide": (
						f"Estimated savings: ~₹{reg_cmp['savings']:,.0f} by choosing {rec} Regime."
						+ (f" Old Regime needs ~₹{reg_cmp['extra_deductions_for_old']:,.0f} extra deductions to break even." if reg_cmp.get("extra_deductions_for_old", 0) >= 1000 and rec == "New" else "")
					),
				}
				if rec == "New":
					extra_txt = (
						f" Old needs ~₹{reg_cmp['extra_deductions_for_old']:,.0f} more deductions to break even."
						if reg_cmp["extra_deductions_for_old"] >= 1000
						else ""
					)
					_add(
						cards,
						f"tax_regime_advice_{fy_label}",
						"info",
						"Tax Regime",
						f"New Regime looks better ({fy_label}): saves ~₹{reg_cmp['savings']:,.0f}",
						f"Est. tax on ₹{reg_cmp['gross_income']:,.0f} FY income: New ₹{reg_cmp['tax_new']:,.0f} vs Old ₹{reg_cmp['tax_old']:,.0f} (with ₹{reg_cmp['deductions_old']:,.0f} deductions).{extra_txt}",
						action_label="Tax Pack",
						tab="reports",
						subtab="tax-pack",
						score=89 if is_q4 else 76,
						disclaimer=True,
						details=reg_details,
					)
				elif rec == "Old":
					_add(
						cards,
						f"tax_regime_advice_{fy_label}",
						"warn" if is_q4 else "info",
						"Tax Regime",
						f"Old Regime looks better ({fy_label}): saves ~₹{reg_cmp['savings']:,.0f}",
						f"Est. tax on ₹{reg_cmp['gross_income']:,.0f} FY income: Old ₹{reg_cmp['tax_old']:,.0f} (with ₹{reg_cmp['deductions_old']:,.0f} deductions) vs New ₹{reg_cmp['tax_new']:,.0f}.",
						action_label="Tax Pack",
						tab="reports",
						subtab="tax-pack",
						score=91 if is_q4 else 78,
						disclaimer=True,
						details=reg_details,
					)
				else:
					_add(
						cards,
						f"tax_regime_advice_{fy_label}",
						"info",
						"Tax Regime",
						f"New & Old Regime roughly tied ({fy_label})",
						f"Est. tax: New ₹{reg_cmp['tax_new']:,.0f} vs Old ₹{reg_cmp['tax_old']:,.0f}. New Regime is simpler unless claiming extra deductions.",
						action_label="Tax Pack",
						tab="reports",
						subtab="tax-pack",
						score=54,
						disclaimer=True,
						details=reg_details,
					)

			if regime == "Old":
				for sec in tp.get("sections") or []:
					cap = flt(sec.get("cap"))
					head = flt(sec.get("headroom"))
					code = str(sec.get("code") or "")
					if cap > 0 and head >= 5000 and code in ("80C", "80D", "80CCD(1B)"):
						_add(
							cards,
							f"tax_sec_{code}_{fy_label}",
							"warn" if is_q4 else "info",
							"Tax",
							f"{code} headroom: ₹{head:,.0f} left ({fy_label})",
							f"Claimed ₹{flt(sec.get('amount')):,.0f} of ₹{cap:,.0f} limit under Old Regime. Consider eligible tax-saving contribution before 31 Mar.",
							action_label="Tax Pack",
							tab="reports",
							subtab="tax-pack",
							score=84 if is_q4 else 60,
							disclaimer=True,
						)
	except Exception:
		pass

	# Fetch Credit Card cycle balances once (used for Cash Yield reserve & Utilization checks)
	cc_data = {}
	cc_owed_total = 0.0
	cc_fetch_ok = False
	try:
		from family_erp.api.planning import get_credit_card_cycles

		cc_data = get_credit_card_cycles(company=company) or {}
		cc_owed_total = round(
			sum(max(0.0, flt(card.get("current_owed") or 0)) for card in (cc_data.get("cards") or [])),
			2,
		)
		cc_fetch_ok = True
	except Exception:
		frappe.logger("family_erp").warning(f"Advisory CC cycles fetch failed: {frappe.get_traceback()}")

	# 4. Optimal Cash / Bank Balance & Emergency Reserve Advisory (net of Credit Card dues)
	bank_bal_map = {}
	try:
		bank_rows = frappe.db.sql(
			"""SELECT acc.name, acc.account_name, acc.account_type, acc.parent_account,
			          ROUND(SUM(gle.debit - gle.credit), 2) AS bal
			   FROM `tabGL Entry` gle
			   INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company = %s AND gle.is_cancelled = 0
			     AND acc.account_type IN ('Bank', 'Cash') AND acc.is_group = 0 AND acc.disabled = 0
			     AND (LOWER(acc.parent_account) LIKE 'bank accounts%%' OR LOWER(acc.parent_account) LIKE 'cash in hand%%')
			   GROUP BY acc.name, acc.account_name, acc.account_type, acc.parent_account
			   ORDER BY bal DESC""",
			(company,),
			as_dict=True,
		)
		non_clear = [b for b in bank_rows if not _is_clearing_account_name(b.account_name or b.name)]
		total_bank = round(sum(flt(b.bal) for b in non_clear), 2)

		exp_start = str(add_days(t_d, -89))
		exp_90d = flt(
			frappe.db.sql(
				"""SELECT COALESCE(SUM(gle.debit - gle.credit), 0)
				   FROM `tabGL Entry` gle
				   INNER JOIN `tabAccount` acc ON acc.name = gle.account
				   WHERE gle.company = %s AND gle.is_cancelled = 0
				     AND acc.root_type = 'Expense'
				     AND gle.voucher_type != 'Period Closing Voucher'
				     AND gle.posting_date BETWEEN %s AND %s""",
				(company, exp_start, str(t_d)),
			)[0][0]
		)
		avg_monthly_exp = round(max(0.0, exp_90d / 3.0), 2)
		liquid_mf_val = round(
			sum(
				flt(h.get("current_value"))
				for h in holdings
				if isinstance(h, dict)
				and h.get("asset_class") == "Mutual Fund"
				and any(
					k in str(h.get("name") or "").lower()
					for k in ("arbitrage", "arbfd", "ar f", "liquid", "overnight", "short term", "stf", "sdf", "money market")
				)
			),
			2,
		)

		pos = _evaluate_cash_position(total_bank, liquid_mf_val, avg_monthly_exp, cc_owed=cc_owed_total, cfg=adv_cfg)
		fwd = _compute_forward_30d_cashflow(company, t_d)
		bank_bal_map = {b.name: flt(b.bal) for b in non_clear}
		if pos:
			cash_rows = [
				{
					"name": str(b.account_name or b.name).replace("Bank - ", "").replace("Cash - ", "").strip(),
					"holder": "Cash" if str(b.account_type or "").lower() == "cash" or "cash in hand" in str(b.parent_account or "").lower() else "Bank",
					"value": round(flt(b.bal), 2),
					"c1": f"{(flt(b.bal) / pos['avg_monthly_exp']):.1f} mo",
					"c1_num": flt(b.bal) if flt(b.bal) < 0 else None,
					"c2": f"{(flt(b.bal) / pos['gross_bank'] * 100.0):.0f}%" if pos["gross_bank"] > 0 else "—",
					"c2_num": None,
				}
				for b in non_clear
				if abs(flt(b.bal)) >= 1000
			]
			if pos["cc_owed"] >= 1:
				cash_rows.append({
					"name": "Less: Credit Card Dues (reserved)",
					"holder": "CC Dues",
					"value": -round(pos["cc_owed"], 2),
					"c1": f"-{(pos['cc_owed'] / pos['avg_monthly_exp']):.1f} mo",
					"c1_num": -pos["cc_owed"],
					"c2": "—",
					"c2_num": None,
				})
			cc_note = f" Net of ₹{pos['cc_owed']:,.0f} unpaid credit card dues (gross Bank/Cash ₹{pos['gross_bank']:,.0f})." if pos["cc_owed"] >= 1 else ""
			fwd_note = (
				f" Est. next 30d recurring/lease cash flow: +₹{fwd['inflow']:,.0f} in / -₹{fwd['outflow']:,.0f} out (net {fwd['net']:+,.0f})."
				if (fwd["inflow"] > 0 or fwd["outflow"] > 0) else ""
			)
			cash_details = {
				"columns": ["Account", "Type", "Balance", "Months", "Share"],
				"rows": cash_rows,
				"total_value": pos["bank"],
				"guide": (
					f"90-day avg monthly spend: ₹{pos['avg_monthly_exp']:,.0f}.{cc_note}{fwd_note} "
					f"Healthy operating buffer in Bank/Cash: ₹{pos['op_min']:,.0f}–₹{pos['op_target']:,.0f} ({pos['cfg']['op_min_months']:g}–{pos['cfg']['op_target_months']:g}× spend). "
					f"Emergency pool (Net Free Cash + Arbitrage/Liquid/STF MFs): ₹{pos['emergency_total']:,.0f} ({pos['em_months']} mo vs {pos['cfg']['emergency_months']:g} mo target ₹{pos['em_target']:,.0f})."
				),
			}
			if pos["bank_shortfall"] >= 10000:
				_add(
					cards,
					"optimal_cash_low",
					"warn",
					"Liquidity",
					f"Low bank cash: ₹{pos['bank']:,.0f} net ({pos['bank_months']} mo spend)",
					f"After reserving ₹{pos['cc_owed']:,.0f} credit card dues, keep at least ₹{pos['op_min']:,.0f}–₹{pos['op_target']:,.0f} in bank accounts (shortfall ~₹{pos['bank_shortfall']:,.0f}).",
					action_label="View Accounts",
					tab="accounts",
					subtab="accounts-all",
					score=83,
					details=cash_details,
				)
			elif pos["excess_bank"] >= 100000 and cc_fetch_ok:
				_add(
					cards,
					"optimal_cash_excess",
					"info",
					"Cash Yield",
					f"Excess idle bank cash: ~₹{pos['excess_bank']:,.0f} above optimal",
					f"Net free Bank/Cash is ₹{pos['bank']:,.0f} ({pos['bank_months']} mo spend, after ₹{pos['cc_owed']:,.0f} CC dues) vs optimal ₹{pos['op_min']:,.0f}–₹{pos['op_target']:,.0f}. Shifting excess to Arbitrage/Liquid/FD could add ~₹{pos['est_annual_upside']:,.0f}/yr (~3.5% spread).",
					action_label="View Accounts",
					tab="accounts",
					subtab="accounts-all",
					score=66,
					disclaimer=True,
					details=cash_details,
				)
			elif cc_fetch_ok:
				_add(
					cards,
					"optimal_cash_healthy",
					"info",
					"Cash Yield",
					f"Optimal bank cash: ₹{pos['bank']:,.0f} net ({pos['bank_months']} mo spend)",
					f"After reserving ₹{pos['cc_owed']:,.0f} CC dues, cash is within the healthy {pos['cfg']['op_min_months']:g}–{pos['cfg']['op_max_months']:g}× operating range. Total emergency reserve (incl. liquid MFs): ₹{pos['emergency_total']:,.0f} ({pos['em_months']} mo).",
					action_label="View Accounts",
					tab="accounts",
					subtab="accounts-all",
					score=22,
					details=cash_details,
				)

			if pos["em_shortfall"] >= 25000:
				_add(
					cards,
					"emergency_fund_gap",
					"warn",
					"Liquidity",
					f"Emergency reserve below {pos['cfg']['emergency_months']:g} mo: ₹{pos['em_shortfall']:,.0f} short",
					f"Net free Bank/Cash (₹{pos['bank']:,.0f}) + Arbitrage/Liquid/STF MFs (₹{pos['liquid_mf']:,.0f}) = ₹{pos['emergency_total']:,.0f} ({pos['em_months']} mo vs {pos['cfg']['emergency_months']:g} mo target ₹{pos['em_target']:,.0f} at ₹{pos['avg_monthly_exp']:,.0f}/mo).",
					action_label="View Holdings",
					tab="accounts",
					subtab="accounts-holdings",
					score=71,
				)
	except Exception:
		frappe.logger("family_erp").warning(f"Advisory cash check failed: {frappe.get_traceback()}")

	# 5. Credit Card Utilization (>30%) & Per-Account Auto-Debit Readiness
	try:
		cc_cfg = json.loads(frappe.db.get_default(f"family_cc_settings::{company}") or "{}")
		for card in cc_data.get("cards") or []:
			acct = card.get("account") or ""
			cfg_row = cc_cfg.get(acct) or {}
			lim = flt(cfg_row.get("credit_limit") or cfg_row.get("limit") or card.get("credit_limit") or 0)
			owed = flt(card.get("current_owed") or 0)
			pay_acct = str(cfg_row.get("pay_account") or "").strip()
			if pay_acct and owed >= 1000 and pay_acct in bank_bal_map and bank_bal_map[pay_acct] < owed:
				_add(
					cards,
					f"cc_shortfall_{acct}",
					"high",
					"Credit Cards",
					f"Auto-debit risk: {card.get('account_name') or acct}",
					f"{pay_acct} has ₹{bank_bal_map[pay_acct]:,.0f}, below card balance ₹{owed:,.0f}. Top up before due date to avoid bounce/interest.",
					action_label="Credit Cards",
					tab="accounts",
					subtab="accounts-cards",
					score=93,
				)
			if lim > 0 and owed > 0:
				util = (owed / lim) * 100.0
				if util >= 30.0:
					_add(
						cards,
						f"cc_util_{acct}",
						"high" if util >= 50.0 else "warn",
						"Credit Cards",
						f"{card.get('account_name') or acct}: {util:.0f}% limit used",
						f"Balance ₹{owed:,.0f} on ₹{lim:,.0f} limit. Keeping utilization below 30% helps maintain a strong CIBIL score.",
						action_label="Credit Cards",
						tab="accounts",
						subtab="accounts-cards",
						score=88 if util >= 50.0 else 74,
					)
	except Exception:
		pass

	# 6. High-ROI Loan Prepayment Check
	try:
		from family_erp.api.tier2 import get_loans

		prev_fd_co_ln = frappe.form_dict.get("company")
		try:
			if company:
				frappe.form_dict["company"] = company
			ln_res = get_loans() or {}
		finally:
			if prev_fd_co_ln is None:
				frappe.form_dict.pop("company", None)
			else:
				frappe.form_dict["company"] = prev_fd_co_ln
		high_loans = [
			l for l in (ln_res.get("loans") or [])
			if flt(l.get("principal") or l.get("live_balance")) > 50000 and flt(l.get("annual_rate") or l.get("implied_rate")) >= 8.5
		]
		if high_loans:
			top_ln = max(high_loans, key=lambda x: flt(x.get("annual_rate") or x.get("implied_rate")))
			roi = flt(top_ln.get("annual_rate") or top_ln.get("implied_rate"))
			bal = flt(top_ln.get("principal") or top_ln.get("live_balance"))
			ann_int = round(bal * (roi / 100.0), 0)
			_add(
				cards,
				f"loan_prepay_{top_ln.get('id') or top_ln.get('name')}",
				"info",
				"Loans",
				f"Loan prepayment check: {top_ln.get('name')} ({roi:.2f}%)",
				f"Balance ₹{bal:,.0f} (~₹{ann_int:,.0f}/yr interest). Prepaying surplus saves a guaranteed {roi:.2f}% pre-tax return.",
				action_label="Simulate Prepay",
				tab="accounts",
				subtab="accounts-loans",
				score=64,
			)
	except Exception:
		pass

	# 7. Upcoming Dues Count (TNEB / Leases / Cards overdue or due within 7 days)
	try:
		from family_erp.api.insights import get_upcoming_due

		dues = (get_upcoming_due(days_ahead=7, company=company) or {}).get("items") or []
		overdue = [d for d in dues if d.get("overdue")]
		if overdue:
			ov_amt = round(sum(flt(d.get("amount")) for d in overdue), 2)
			_add(
				cards,
				"overdue_dues_summary",
				"high",
				"Bills",
				f"{len(overdue)} overdue bill(s): ₹{ov_amt:,.0f}",
				"Check TNEB, credit card statements, or unbilled leases to avoid late fees.",
				action_label="Review Dues",
				tab=overdue[0].get("tab") or "dashboard",
				subtab=overdue[0].get("subtab") or "",
				score=96,
			)
	except Exception:
		pass

	# 8. Database Backup Freshness Check (alerts only if latest DB backup > 3 days old or missing)
	try:
		import os
		import time as _time

		bdir = frappe.get_site_path("private", "backups")
		db_files = [
			os.path.join(bdir, fn)
			for fn in (os.listdir(bdir) if os.path.isdir(bdir) else [])
			if fn.endswith("database.sql.gz") or fn.endswith("database.sql")
		]
		if not db_files:
			_add(
				cards,
				"backup_missing",
				"warn",
				"System",
				"No local database backup found",
				"Run `bench backup` or enable scheduled backups to protect your ledger data.",
				score=70,
			)
		else:
			newest = max(os.path.getmtime(p) for p in db_files)
			age_days = (_time.time() - newest) / 86400.0
			if age_days > 3.0:
				_add(
					cards,
					"backup_stale",
					"warn",
					"System",
					f"Last database backup is {int(age_days)} day(s) old",
					"Verify your automated backup cron so recent statement imports are safely backed up.",
					score=70,
				)
	except Exception:
		pass

	# 9. Statement Watchdog: failed logs (last 30d) & overdue recurring statements (>40d)
	try:
		cutoff_30 = str(add_days(t_d, -30))
		failed_logs = frappe.db.sql(
			"""SELECT name, statement_rule, subject, received_on, LEFT(COALESCE(error_log, ''), 120) AS err
			   FROM `tabEmail Statement Log`
			   WHERE company = %s AND status = 'Failed' AND received_on >= %s
			   ORDER BY received_on DESC
			   LIMIT 10""",
			(company, cutoff_30),
			as_dict=True,
		)
		if failed_logs:
			_add(
				cards,
				"stmt_watchdog_failed",
				"high",
				"Statements",
				f"{len(failed_logs)} statement(s) failed to parse (last 30d)",
				"Check Automation → Statement Logs to fix password or parser issues so your ledger stays complete.",
				action_label="Statement Logs",
				tab="automation",
				subtab="auto-logs",
				score=92,
				details={
					"columns": ["Rule / Subject", "Date", "Log", "Status", ""],
					"rows": [
						{
							"name": str(f.statement_rule or f.subject or f.name)[:52],
							"holder": str(f.received_on or "")[:10],
							"value": 0,
							"c1": "Failed",
							"c1_num": -1,
							"c2": str(f.name),
							"c2_num": None,
						}
						for f in failed_logs
					],
					"guide": "Failed statement imports leave gaps in bank/credit card balances. Open Statement Logs to inspect the error or retry with the right password.",
				},
			)

		rule_rows = frappe.db.sql(
			"""SELECT r.name, r.parser_key, MAX(l.received_on) AS last_rx
			   FROM `tabStatement Email Rule` r
			   LEFT JOIN `tabEmail Statement Log` l
			     ON l.statement_rule = r.name AND l.company = r.company
			   WHERE r.company = %s AND r.enabled = 1
			   GROUP BY r.name, r.parser_key""",
			(company,),
			as_dict=True,
		)
		overdue_rules = _classify_overdue_rules(rule_rows, t_d, stale_days=40)
		if overdue_rules:
			_add(
				cards,
				"stmt_watchdog_overdue",
				"warn",
				"Statements",
				f"{len(overdue_rules)} statement rule(s) overdue (>40 days)",
				"These active rules previously received statements but haven't logged a new one in over 40 days.",
				action_label="Statement Logs",
				tab="automation",
				subtab="auto-logs",
				score=69,
				details={
					"columns": ["Rule Name", "Last Received", "Days Ago", "Status", ""],
					"rows": [
						{
							"name": nm,
							"holder": last_s,
							"value": days_ago,
							"c1": f"{days_ago}d ago",
							"c1_num": -days_ago,
							"c2": "Overdue",
							"c2_num": -1,
						}
						for nm, last_s, days_ago in overdue_rules
					],
					"guide": "Forward the missing monthly statement email (or disable unused/closed account rules under Automation → Rules).",
				},
			)
	except Exception:
		frappe.logger("family_erp").warning(f"Advisory statement watchdog failed: {frappe.get_traceback()}")

	# Unredeemed / pending GyFTR gift vouchers waiting in Statement Staging
	try:
		pending_vouchers = frappe.db.sql(
			"""SELECT r.parent AS log_name, r.tx_date, r.amount, r.narration, r.suggested_account
			   FROM `tabStatement Staged Row` r
			   INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
			   WHERE l.company = %s
			     AND r.stage_status = 'Pending'
			     AND (r.target_account LIKE '%%Gyftr%%' OR BINARY r.narration LIKE 'GyFTR %%')
			   ORDER BY r.tx_date ASC, r.parent ASC, r.idx ASC
			   LIMIT 50""",
			(company,),
			as_dict=True,
		)
		if pending_vouchers:
			total_val = round(sum(flt(v.amount) for v in pending_vouchers), 2)
			unmapped_cnt = sum(1 for v in pending_vouchers if not str(v.suggested_account or "").strip())
			oldest_dt = str(pending_vouchers[0].tx_date or "")[:10]
			msg_parts = [
				f"₹{total_val:,.0f} across {len(pending_vouchers)} unredeemed/pending GyFTR voucher(s) (oldest: {oldest_dt})."
			]
			if unmapped_cnt:
				msg_parts.append(f"{unmapped_cnt} row(s) still need an expense account picked.")
			_add(
				cards,
				"unredeemed_gyftr_vouchers",
				"warn",
				"Vouchers",
				f"{len(pending_vouchers)} pending/unredeemed voucher(s) (₹{total_val:,.0f})",
				" ".join(msg_parts),
				action_label="Statement Logs",
				tab="automation",
				subtab="auto-logs",
				score=72,
				details={
					"columns": ["Voucher", "Date", "Amount", "Log", "Status"],
					"rows": [
						{
							"name": str(v.narration or "GyFTR Voucher")[:52],
							"holder": str(v.tx_date or "")[:10],
							"value": flt(v.amount),
							"c1": str(v.log_name),
							"c1_num": None,
							"c2": "Needs Account" if not str(v.suggested_account or "").strip() else "Pending Import",
							"c2_num": -1 if not str(v.suggested_account or "").strip() else 0,
						}
						for v in pending_vouchers
					],
					"guide": "Redeem or assign an expense account to these vouchers under Automation → Statement Logs so your Gyftr Vouchers clearing balance stays accurate.",
				},
			)
	except Exception:
		frappe.logger("family_erp").warning(f"Advisory voucher check failed: {frappe.get_traceback()}")

	# Zakaath Advisor (opt-in memo jewellery + reconciled GL/MF holdings)
	try:
		_add_zakaath_advisory(cards, company, fy_label)
	except Exception:
		frappe.logger("family_erp").warning(f"Advisory Zakaath check failed: {frappe.get_traceback()}")

	# Filter out dismissed cards and rank highest score first
	visible = [c for c in cards if c["id"] not in dismissed]
	visible.sort(key=lambda x: -flt(x.get("score")))

	return {
		"ok": True,
		"can_write": can_write,
		"fy": fy_label,
		"tax_regime": regime,
		"items": visible,
		"total_count": len(visible),
		"dismissed_count": len([c for c in cards if c["id"] in dismissed]),
	}


@frappe.whitelist()
def get_home_advisories(tax_regime=None):
	"""Return prioritized, dismissible Smart Advisory cards for the active portal company."""
	company, can_write = _resolve_portal_company()
	return get_home_advisories_for_company(company, tax_regime=tax_regime, can_write=can_write)


@frappe.whitelist(methods=["POST"])
def dismiss_home_advisory(advisory_id, days=30):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	aid = str(advisory_id or "").strip()
	if not aid:
		frappe.throw(_("advisory_id is required."))
	until_dt = str(add_days(getdate(today()), max(1, min(365, cint(days or 30)))))

	def _upd(cur):
		d = cur if isinstance(cur, dict) else {}
		d[aid] = until_dt
		return d

	_locked_update_default_json(_dismiss_key(company), _upd, default={})
	return {"ok": True, "advisory_id": aid, "until": until_dt}


@frappe.whitelist(methods=["POST"])
def restore_home_advisories():
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	frappe.db.set_default(_dismiss_key(company), "{}")
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def set_advisory_tax_regime(regime):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	val = str(regime or "New").strip().title()
	if val not in ("New", "Old"):
		frappe.throw(_("Regime must be 'New' or 'Old'."))
	frappe.db.set_default(_regime_key(company), val)
	return {"ok": True, "tax_regime": val}


@frappe.whitelist()
def get_advisory_settings():
	company, can_write = _resolve_portal_company()
	return {"ok": True, "can_write": can_write, "settings": _load_advisory_settings(company)}


@frappe.whitelist(methods=["POST"])
def save_advisory_settings(settings_json):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	raw = json.loads(settings_json) if isinstance(settings_json, str) else (settings_json or {})
	cleaned = _clamp_advisory_settings(raw)
	frappe.db.set_default(_settings_key(company), json.dumps(cleaned))
	return {"ok": True, "settings": cleaned}


def _zakaath_key(company):
	return f"family_zakaath_profile::{company}"


def _jewel_meta_key(company):
	return f"family_jewellery_meta::{company}"


def _load_jewellery_meta(company):
	raw = frappe.db.get_default(_jewel_meta_key(company)) or "{}"
	try:
		data = json.loads(raw)
		return data if isinstance(data, dict) else {}
	except Exception:
		return {}


def _save_jewellery_meta(company, data):
	frappe.db.set_default(_jewel_meta_key(company), json.dumps(data or {}))


def _jewel_tx_log_key(company):
	return f"family_jewellery_tx_log::{company}"


def _load_jewellery_tx_log(company):
	raw = frappe.db.get_default(_jewel_tx_log_key(company)) or "{}"
	try:
		data = json.loads(raw)
		return data if isinstance(data, dict) else {}
	except Exception:
		return {}


def _save_jewellery_tx_log(company, data):
	frappe.db.set_default(_jewel_tx_log_key(company), json.dumps(data or {}))


def recompute_jewellery_account_weights(company, account=None):
	"""Recompute total_grams & exempt_grams from active (submitted) entries in family_jewellery_tx_log."""
	tx_log = _load_jewellery_tx_log(company)
	jmeta = _load_jewellery_meta(company)
	if not tx_log:
		return jmeta

	# Prune cancelled/deleted vouchers and group active entries by account
	active_by_acc = {}
	dirty_log = False
	for vno, entry in list(tx_log.items()):
		if not isinstance(entry, dict):
			tx_log.pop(vno, None)
			dirty_log = True
			continue
		acc = str(entry.get("account") or "").strip()
		if not acc:
			continue
		is_manual_adj = str(vno).startswith("JADJ-")
		if not is_manual_adj:
			docstatus = frappe.db.get_value("Journal Entry", vno, "docstatus")
			if docstatus != 1:
				tx_log.pop(vno, None)
				dirty_log = True
				continue
		active_by_acc.setdefault(acc, []).append((str(entry.get("posting_date") or ""), vno, entry))

	if dirty_log:
		_save_jewellery_tx_log(company, tx_log)

	target_accs = [account] if account else list(set(list(active_by_acc.keys()) + list(jmeta.keys())))
	dirty_meta = False
	for acc in target_accs:
		if not acc or acc not in jmeta:
			continue
		entries = active_by_acc.get(acc)
		if not entries:
			continue
		entries.sort(key=lambda t: (t[0], t[1]))
		tot_g = 0.0
		ex_g = 0.0
		for _, _, e in entries:
			act = str(e.get("action") or "buy").lower()
			wt = max(0.0, flt(e.get("grams")))
			ex_delta = flt(e.get("exempt_grams")) if "exempt_grams" in e and e.get("exempt_grams") is not None else (wt if cint(e.get("is_exempt_wear")) else 0.0)
			if act in ("opening", "buy", "adjust"):
				tot_g += wt
				ex_g += max(0.0, ex_delta)
			elif act == "sell":
				tot_g = max(0.0, tot_g - wt)
				ex_g = max(0.0, ex_g - max(0.0, ex_delta))
		ex_g = min(tot_g, ex_g)
		cur = dict(jmeta.get(acc) or {})
		cur["total_grams"] = round(tot_g, 2)
		cur["exempt_grams"] = round(ex_g, 2)
		jmeta[acc] = cur
		dirty_meta = True

	if dirty_meta:
		_save_jewellery_meta(company, jmeta)
	return jmeta


def on_je_cancel_sync_jewellery(doc, method=None):
	"""Hook called on Journal Entry on_cancel to keep jewellery grams in sync."""
	try:
		company = doc.company
		if not company:
			return
		tx_log = _load_jewellery_tx_log(company)
		if doc.name not in tx_log:
			return
		acc = tx_log[doc.name].get("account")
		recompute_jewellery_account_weights(company, account=acc)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Jewellery JE cancel sync failed")


@frappe.whitelist()
def get_jewellery_accounts_list():
	company, _can_write = _resolve_portal_company()
	jmeta = _load_jewellery_meta(company)
	accounts = [k for k, v in jmeta.items() if isinstance(v, dict) and v.get("is_jewellery")]
	return {"ok": True, "accounts": accounts}


@frappe.whitelist()
def get_jewellery_tx_history(account):
	company, _can_write = _resolve_portal_company()
	acc_name = str(account or "").strip()
	tx_log = _load_jewellery_tx_log(company)
	items = []
	for vno, e in tx_log.items():
		if not isinstance(e, dict) or e.get("account") != acc_name:
			continue
		if not str(vno).startswith("JADJ-"):
			if frappe.db.get_value("Journal Entry", vno, "docstatus") != 1:
				continue
		items.append({"voucher_no": vno, **e})
	items.sort(key=lambda x: (str(x.get("posting_date") or ""), str(x.get("voucher_no") or "")), reverse=True)
	return {"ok": True, "transactions": items}


@frappe.whitelist()
def get_jewellery_tx_detail(voucher_no):
	company, _can_write = _resolve_portal_company()
	vno = str(voucher_no or "").strip()
	tx_log = _load_jewellery_tx_log(company)
	entry = tx_log.get(vno)
	if not entry:
		return {"ok": False}
	return {"ok": True, "voucher_no": vno, "entry": entry}


@frappe.whitelist()
def fetch_metal_market_rates(force=0):
	"""Fetch live Gold (24K) and Silver (999) INR/gram rates from Yahoo Finance (cached 12h)."""
	import time as _time
	cache_key = "family_metal_rates_cache"
	now_ts = int(_time.time())
	cached = {}
	try:
		cached = json.loads(frappe.db.get_default(cache_key) or "{}") or {}
	except Exception:
		cached = {}

	if not cint(force) and cached.get("gold_24k") and (now_ts - cint(cached.get("fetched_at") or 0)) < 43200:
		return {"ok": True, "cached": True, **cached}

	try:
		import requests
		hdr = {"User-Agent": "Mozilla/5.0"}

		def _last_px(sym):
			r = requests.get(
				f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=1d",
				headers=hdr,
				timeout=8,
			)
			r.raise_for_status()
			return float(r.json()["chart"]["result"][0]["meta"]["regularMarketPrice"])

		xau = _last_px("GC=F")
		xag = _last_px("SI=F")
		usdinr = _last_px("INR=X")
		troy_oz_g = 31.1034768
		gold_24k = round(xau * usdinr / troy_oz_g, 2)
		silver_999 = round(xag * usdinr / troy_oz_g, 2)
		payload = {
			"gold_24k": gold_24k,
			"gold_22k": round(gold_24k * 22.0 / 24.0, 2),
			"silver_999": silver_999,
			"usdinr": round(usdinr, 2),
			"fetched_at": now_ts,
			"source": "Yahoo Finance (GC=F, SI=F, INR=X)",
		}
		frappe.db.set_default(cache_key, json.dumps(payload))
		frappe.db.commit()
		return {"ok": True, "cached": False, **payload}
	except Exception as exc:
		if cached.get("gold_24k"):
			return {"ok": True, "cached": True, "stale": True, **cached}
		return {
			"ok": False,
			"error": str(exc),
			"gold_24k": 10000.0,
			"silver_999": 128.0,
		}


def _default_zakaath_profile():
	return {
		"enabled": True,
		"include_personal_jewellery": True,
		"gold_rate_24k": 10000.0,  # user-editable INR per gram (24K)
		"nisab_gold_grams": 87.48,
		"equity_zakatable_pct": 100.0,  # 100% market value or e.g. 25-33% per scholarly preference
		"include_pf": False,
		"include_receivables": True,
		"deduct_long_term_debt": False,
		"holder_mappings": {},  # optional e.g. {"Ibbu": "Ibbu"} or {"Child": "Parent"}
		"account_owner_map": {},  # explicit {"Bank - SBI Faisal - FH": "Faisal", ...}
		"ibbu_beneficial_owner": "",  # legacy alias mapped into holder_mappings["Ibbu"] if set
		"mehr_tolas": 0.0,  # optional memo note (e.g. deferred Mehr)
		"mehr_settlement_note": "",
		"jewellery_items": [],
	}


def _load_zakaath_profile(company):
	raw = frappe.db.get_default(_zakaath_key(company)) or ""
	base = _default_zakaath_profile()
	if raw:
		try:
			parsed = json.loads(raw)
			if isinstance(parsed, dict):
				base.update({k: v for k, v in parsed.items() if k in base})
		except Exception:
			pass
	if not isinstance(base.get("jewellery_items"), list):
		base["jewellery_items"] = []
	if not isinstance(base.get("holder_mappings"), dict):
		base["holder_mappings"] = {}
	if not isinstance(base.get("account_owner_map"), dict):
		base["account_owner_map"] = {}
	# Preserve legacy ibbu_beneficial_owner smoothly
	if base.get("ibbu_beneficial_owner") and "Ibbu" not in base["holder_mappings"]:
		base["holder_mappings"]["Ibbu"] = str(base["ibbu_beneficial_owner"]).strip()
	base["gold_rate_24k"] = max(1.0, flt(base.get("gold_rate_24k") or 10000.0))
	base["nisab_gold_grams"] = max(1.0, flt(base.get("nisab_gold_grams") or 87.48))
	base["equity_zakatable_pct"] = max(0.0, min(100.0, flt(base.get("equity_zakatable_pct") if base.get("equity_zakatable_pct") is not None else 100.0)))
	return base


def _household_members_key(company):
	return f"family_household_members::{company}"


def _load_household_members(company):
	raw = frappe.db.get_default(_household_members_key(company)) or ""
	if raw:
		try:
			parsed = json.loads(raw)
			if isinstance(parsed, list):
				cleaned = []
				seen = set()
				for m in parsed:
					if not isinstance(m, dict):
						continue
					nm = str(m.get("name") or "").strip()
					if not nm or nm in seen:
						continue
					seen.add(nm)
					cleaned.append({
						"id": str(m.get("id") or f"hm-{re.sub(r'[^a-z0-9]+', '-', nm.lower()).strip('-')}"),
						"name": nm,
						"relation": str(m.get("relation") or "").strip(),
						"is_primary": bool(m.get("is_primary")),
					})
				if cleaned:
					return cleaned
		except Exception:
			pass
	default_name = str(company or "Primary").replace(" Household", "").strip() or "Primary"
	return [{"id": f"hm-{default_name.lower().replace(' ', '-')}", "name": default_name, "relation": "Self", "is_primary": True}]


@frappe.whitelist()
def get_household_members():
	company, can_write = _resolve_portal_company()
	return {"ok": True, "company": company, "can_write": can_write, "members": _load_household_members(company)}


@frappe.whitelist(methods=["POST"])
def save_household_members(members_json):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	raw = json.loads(members_json) if isinstance(members_json, str) else (members_json or [])
	if not isinstance(raw, list):
		frappe.throw(_("members_json must be a JSON array."))
	cleaned = []
	seen = set()
	for m in raw:
		if not isinstance(m, dict):
			continue
		nm = str(m.get("name") or "").strip()[:32]
		if not nm or nm in seen:
			continue
		seen.add(nm)
		cleaned.append({
			"id": str(m.get("id") or f"hm-{re.sub(r'[^a-z0-9]+', '-', nm.lower()).strip('-')}"),
			"name": nm,
			"relation": str(m.get("relation") or "").strip()[:32],
			"is_primary": bool(m.get("is_primary")),
		})
	if not cleaned:
		default_name = str(company or "Primary").replace(" Household", "").strip() or "Primary"
		cleaned = [{"id": f"hm-{default_name.lower().replace(' ', '-')}", "name": default_name, "relation": "Self", "is_primary": True}]
	if not any(m["is_primary"] for m in cleaned):
		cleaned[0]["is_primary"] = True
	frappe.db.set_default(_household_members_key(company), json.dumps(cleaned))
	return {"ok": True, "company": company, "members": cleaned}


def _discover_zakaath_members(company, holdings, prof):
	"""Return (primary_owner, known_owners_list) from Household Members, holdings & jewellery.
	Intentionally does NOT read Family Group Member (which tracks separate inter-company entities)."""
	hm = _load_household_members(company)
	primary = next((m["name"] for m in hm if m.get("is_primary")), hm[0]["name"])
	known = [primary]

	def _add_name(nm):
		n = str(nm or "").strip()
		if n and n not in known and len(n) <= 32:
			known.append(n)

	# 1. Explicit Household Members inside this company
	for m in hm:
		_add_name(m.get("name"))

	# 2. Holdings holder tags
	for h in holdings or []:
		if isinstance(h, dict) and h.get("holder"):
			_add_name(h.get("holder"))

	# 3. Jewellery item owners, holder mappings & explicit account owners
	for item in prof.get("jewellery_items") or []:
		if isinstance(item, dict) and item.get("owner"):
			_add_name(item.get("owner"))
	for k, v in (prof.get("holder_mappings") or {}).items():
		_add_name(k)
		_add_name(v)
	for _, v in (prof.get("account_owner_map") or {}).items():
		_add_name(v)

	return primary, known


def _zakaath_owner_from_account(account_name, primary, known_owners, holder_mappings, account_owner_map=None):
	explicit = (account_owner_map or {}).get(account_name)
	if explicit:
		ex = str(explicit).strip()
		return str((holder_mappings or {}).get(ex) or ex).strip() or primary
	al = str(account_name or "").lower()
	# Skip parent/in-law loan/contact labels that happen to contain a member's name
	if any(skip in al for skip in ("abba", "ammi", "loan -", "due from", "due to")):
		return primary
	# Check longest owner names first (excluding primary so specific names win)
	for owner in sorted((o for o in known_owners if o != primary), key=len, reverse=True):
		ol = owner.lower()
		if len(ol) >= 3 and re.search(rf"\b{re.escape(ol)}\b", al):
			return str((holder_mappings or {}).get(owner) or owner).strip() or primary
	return primary


def _compute_zakaath_summary(company, fy_label=None):
	prof = _load_zakaath_profile(company)
	if not prof.get("enabled"):
		return None

	d_obj = getdate(today())
	fy_lbl, fy_start, fy_end = _current_fy(d_obj)
	if fy_label:
		fy_lbl = fy_label

	gold_24k = flt(prof["gold_rate_24k"])
	nisab_val = round(flt(prof["nisab_gold_grams"]) * gold_24k, 2)
	eq_pct = flt(prof["equity_zakatable_pct"]) / 100.0
	holder_mappings = prof.get("holder_mappings") or {}
	account_owner_map = prof.get("account_owner_map") or {}
	account_rows = []

	# Load holdings once so member discovery can use holder tags
	holdings = []
	try:
		raw_h = json.loads(frappe.db.get_default(f"family_holdings::{company}") or "[]")
		if isinstance(raw_h, list):
			holdings = raw_h
	except Exception:
		holdings = []

	primary, known_owners = _discover_zakaath_members(company, holdings, prof)

	def _blank_bucket():
		return {
			"liquid": 0.0,
			"arb_debt": 0.0,
			"equity_raw": 0.0,
			"equity_zakatable": 0.0,
			"gold_coins": 0.0,
			"pf_included": 0.0,
			"receivables": 0.0,
			"jewellery_pure_grams": 0.0,
			"jewellery_value": 0.0,
			"jewellery_included": 0.0,
			"cc_liab": 0.0,
			"lt_liab": 0.0,
		}

	buckets = {primary: _blank_bucket()}

	# 1. Liquid cash, bank accounts & wallets (split dynamically per owner)
	for r in frappe.db.sql(
		"""SELECT g.account, COALESCE(SUM(g.debit - g.credit), 0) AS bal
		   FROM `tabGL Entry` g
		   JOIN `tabAccount` a ON a.name = g.account
		   WHERE g.is_cancelled = 0 AND g.company = %s AND a.root_type = 'Asset'
		     AND (a.parent_account LIKE 'Bank Accounts%%'
		          OR a.parent_account LIKE 'Cash In Hand%%'
		          OR a.parent_account LIKE 'Wallets%%')
		   GROUP BY g.account""",
		(company,),
		as_dict=True,
	):
		owner = _zakaath_owner_from_account(r.account, primary, known_owners, holder_mappings, account_owner_map)
		buckets.setdefault(owner, _blank_bucket())["liquid"] += flt(r.bal)
		if abs(flt(r.bal)) > 0.01 or r.account in account_owner_map:
			account_rows.append({
				"account": r.account,
				"balance": round(flt(r.bal), 2),
				"owner": owner,
				"explicit": r.account in account_owner_map,
			})

	# 2. Investments from live holdings JSON (split dynamically by holder)
	for h in holdings:
		if not isinstance(h, dict):
			continue
		val = max(0.0, flt(h.get("current_value") or h.get("cost_basis")))
		nm = str(h.get("name") or "").lower()
		ac = str(h.get("asset_class") or "").lower()
		raw_holder = str(h.get("holder") or primary).strip() or primary
		owner = str(holder_mappings.get(raw_holder) or raw_holder).strip() or primary
		b = buckets.setdefault(owner, _blank_bucket())
		if "gold" in nm or "gold" in ac or "g etf" in nm:
			b["gold_coins"] += val
		elif any(k in nm for k in ("arb", "arbitrage", "sdf", "stf", "short term", "liquid", "money market", "debt")):
			b["arb_debt"] += val
		else:
			b["equity_raw"] += val

	if not holdings:
		for r in frappe.db.sql(
			"""SELECT g.account, COALESCE(SUM(g.debit - g.credit), 0) AS bal
			   FROM `tabGL Entry` g
			   JOIN `tabAccount` a ON a.name = g.account
			   WHERE g.is_cancelled = 0 AND g.company = %s
			     AND a.parent_account LIKE 'Investments%%'
			     AND a.name NOT LIKE '%%Provident Fund%%'
			     AND a.name NOT LIKE '%%Gold%%'
			   GROUP BY g.account""",
			(company,),
			as_dict=True,
		):
			owner = _zakaath_owner_from_account(r.account, primary, known_owners, holder_mappings, account_owner_map)
			buckets.setdefault(owner, _blank_bucket())["arb_debt"] += max(0.0, flt(r.bal))

	# Add GL Gold Coins per owner
	for r in frappe.db.sql(
		"""SELECT g.account, COALESCE(SUM(g.debit - g.credit), 0) AS bal
		   FROM `tabGL Entry` g
		   WHERE g.is_cancelled = 0 AND g.company = %s
		     AND g.account LIKE '%%Gold Coins%%'
		   GROUP BY g.account""",
		(company,),
		as_dict=True,
	):
		owner = _zakaath_owner_from_account(r.account, primary, known_owners, holder_mappings, account_owner_map)
		buckets.setdefault(owner, _blank_bucket())["gold_coins"] += max(0.0, flt(r.bal))
		if abs(flt(r.bal)) > 0.01 or r.account in account_owner_map:
			account_rows.append({
				"account": r.account,
				"balance": round(flt(r.bal), 2),
				"owner": owner,
				"explicit": r.account in account_owner_map,
			})

	# 3. Optional Provident Fund (primary owner)
	if prof.get("include_pf"):
		pf_bal = max(
			0.0,
			flt(
				frappe.db.sql(
					"""SELECT COALESCE(SUM(g.debit - g.credit), 0)
					   FROM `tabGL Entry` g
					   WHERE g.is_cancelled = 0 AND g.company = %s
					     AND g.account LIKE '%%Provident Fund%%'""",
					(company,),
				)[0][0],
				2,
			),
		)
		buckets[primary]["pf_included"] += pf_bal

	# 4. Optional Family Receivables (net recoverable -> primary owner)
	if prof.get("include_receivables"):
		recv_bal = max(
			0.0,
			flt(
				frappe.db.sql(
					"""SELECT COALESCE(SUM(g.debit - g.credit), 0)
					   FROM `tabGL Entry` g
					   JOIN `tabAccount` a ON a.name = g.account
					   WHERE g.is_cancelled = 0 AND g.company = %s
					     AND a.parent_account LIKE 'Family Receivables%%'""",
					(company,),
				)[0][0],
				2,
			),
		)
		buckets[primary]["receivables"] += recv_bal

	# 5a. Jewellery Accounts (single source of truth linked from Fixed Assets -> Jewellery)
	jewel_meta = _load_jewellery_meta(company)
	jewellery_accounts = []
	silver_999_rate = 128.0
	try:
		_mr = json.loads(frappe.db.get_default("family_metal_rates_cache") or "{}") or {}
		if flt(_mr.get("silver_999")) > 0:
			silver_999_rate = flt(_mr.get("silver_999"))
	except Exception:
		pass
	for j_acc, jm in jewel_meta.items():
		if not isinstance(jm, dict) or not jm.get("is_jewellery"):
			continue
		if not frappe.db.exists("Account", {"name": j_acc, "company": company, "disabled": 0}):
			continue
		metal = str(jm.get("metal") or "Gold").strip().title()
		if metal not in ("Gold", "Silver"):
			metal = "Gold"
		tot_g = max(0.0, flt(jm.get("total_grams")))
		ex_g = max(0.0, min(tot_g, flt(jm.get("exempt_grams"))))
		karat = max(1.0, flt(jm.get("purity_karat") or (925.0 if metal == "Silver" else 22.0)))
		if metal == "Gold":
			karat = min(24.0, karat)
			purity_factor = karat / 24.0
			rate_per_g = gold_24k
		else:
			purity_factor = (karat / 1000.0) if karat > 24 else (karat / 24.0)
			rate_per_g = silver_999_rate
		ded_pct = max(0.0, min(50.0, flt(jm.get("selling_deduction_pct") or 0.0)))
		net_factor = max(0.0, 1.0 - (ded_pct / 100.0))
		zak_g = max(0.0, tot_g - ex_g)
		owner = _zakaath_owner_from_account(j_acc, primary, known_owners, holder_mappings, account_owner_map)
		b = buckets.setdefault(owner, _blank_bucket())
		pure_zak_g = zak_g * purity_factor
		pure_tot_g = tot_g * purity_factor
		gross_live_val = pure_tot_g * rate_per_g
		live_val = gross_live_val * net_factor
		zak_val = (pure_zak_g * rate_per_g) * net_factor
		book_val = flt(
			frappe.db.sql(
				"""SELECT COALESCE(SUM(debit - credit), 0)
				   FROM `tabGL Entry`
				   WHERE company = %s AND account = %s AND is_cancelled = 0""",
				(company, j_acc),
			)[0][0]
		)
		b["jewellery_pure_grams"] += pure_zak_g
		b["jewellery_value"] += zak_val
		if prof.get("include_personal_jewellery"):
			b["jewellery_included"] += zak_val
		jewellery_accounts.append({
			"account": j_acc,
			"owner": owner,
			"metal": metal,
			"total_grams": round(tot_g, 2),
			"exempt_grams": round(ex_g, 2),
			"zakatable_grams": round(zak_g, 2),
			"purity_karat": round(karat, 1),
			"selling_deduction_pct": round(ded_pct, 2),
			"rate_per_gram": round(rate_per_g, 2),
			"gross_live_value": round(gross_live_val, 2),
			"book_value": round(book_val, 2),
			"live_value": round(live_val, 2),
			"zakatable_value": round(zak_val, 2),
		})
		if not any(ar.get("account") == j_acc for ar in account_rows):
			account_rows.append({
				"account": j_acc,
				"balance": round(live_val, 2),
				"owner": owner,
				"explicit": j_acc in account_owner_map,
			})

	# 5b. Personal Jewellery Memo Items (optional fallback for items not linked to a Jewellery account)
	for item in prof.get("jewellery_items") or []:
		if not isinstance(item, dict):
			continue
		linked_acc = str(item.get("account") or "").strip()
		if linked_acc and linked_acc in jewel_meta:
			continue
		wt = max(0.0, flt(item.get("weight_grams")))
		karat = max(1.0, min(24.0, flt(item.get("purity_karat") or 22.0)))
		owner = str(item.get("owner") or primary).strip() or primary
		b = buckets.setdefault(owner, _blank_bucket())
		pure_g = wt * (karat / 24.0)
		val = pure_g * gold_24k
		b["jewellery_pure_grams"] += pure_g
		b["jewellery_value"] += val
		if prof.get("include_personal_jewellery"):
			b["jewellery_included"] += val

	# 6. Deductible Liabilities (Credit Cards -> primary; optional long-term loans)
	cc_bal = max(
		0.0,
		flt(
			frappe.db.sql(
				"""SELECT COALESCE(SUM(g.credit - g.debit), 0)
				   FROM `tabGL Entry` g
				   JOIN `tabAccount` a ON a.name = g.account
				   WHERE g.is_cancelled = 0 AND g.company = %s
				     AND a.parent_account LIKE 'Credit Cards%%'""",
				(company,),
			)[0][0],
			2,
		),
	)
	buckets[primary]["cc_liab"] += cc_bal
	if prof.get("deduct_long_term_debt"):
		lt_bal = max(
			0.0,
			flt(
				frappe.db.sql(
					"""SELECT COALESCE(SUM(g.credit - g.debit), 0)
					   FROM `tabGL Entry` g
					   JOIN `tabAccount` a ON a.name = g.account
					   WHERE g.is_cancelled = 0 AND g.company = %s
					     AND a.parent_account LIKE 'Loans & Mortgages%%'""",
					(company,),
				)[0][0],
				2,
			),
		)
		buckets[primary]["lt_liab"] += lt_bal

	# Finalize per-person summary (drop empty buckets except primary)
	by_person = {}
	tot_gross = tot_liab = tot_net = tot_due = 0.0
	for owner, b in buckets.items():
		b["liquid"] = round(max(0.0, b["liquid"]), 2)
		b["arb_debt"] = round(b["arb_debt"], 2)
		b["equity_raw"] = round(b["equity_raw"], 2)
		b["equity_zakatable"] = round(b["equity_raw"] * eq_pct, 2)
		b["gold_coins"] = round(b["gold_coins"], 2)
		b["pf_included"] = round(b["pf_included"], 2)
		b["receivables"] = round(b["receivables"], 2)
		b["jewellery_pure_grams"] = round(b["jewellery_pure_grams"], 2)
		b["jewellery_value"] = round(b["jewellery_value"], 2)
		b["jewellery_included"] = round(b["jewellery_included"], 2)
		b["cc_liab"] = round(b["cc_liab"], 2)
		b["lt_liab"] = round(b["lt_liab"], 2)

		gross = round(
			b["liquid"] + b["arb_debt"] + b["equity_zakatable"] + b["gold_coins"]
			+ b["pf_included"] + b["receivables"] + b["jewellery_included"],
			2,
		)
		d_liab = round(b["cc_liab"] + b["lt_liab"], 2)
		net = round(max(0.0, gross - d_liab), 2)
		meets = net >= nisab_val
		due = round(net * 0.025, 2) if meets else 0.0
		if owner != primary and gross <= 0 and b["jewellery_value"] <= 0:
			continue
		b.update({
			"gross_zakatable": gross,
			"deductible_liab": d_liab,
			"net_zakatable": net,
			"meets_nisab": meets,
			"zakaath_due": due,
		})
		by_person[owner] = b
		tot_gross += gross
		tot_liab += d_liab
		tot_net += net
		tot_due += due

	# Paid in current FY
	paid_fy = max(
		0.0,
		flt(
			frappe.db.sql(
				"""SELECT COALESCE(SUM(g.debit - g.credit), 0)
				   FROM `tabGL Entry` g
				   WHERE g.is_cancelled = 0 AND g.company = %s
				     AND g.account LIKE '%%Zakaath%%'
				     AND g.posting_date BETWEEN %s AND %s""",
				(company, fy_start, fy_end),
			)[0][0],
			2,
		),
	)
	remaining_due = round(max(0.0, tot_due - paid_fy), 2)

	account_rows.sort(key=lambda x: (-abs(flt(x.get("balance"))), x.get("account") or ""))
	return {
		"fy": fy_lbl,
		"primary_owner": primary,
		"known_owners": known_owners,
		"account_rows": account_rows,
		"profile": prof,
		"nisab_value": nisab_val,
		"by_person": by_person,
		"jewellery_accounts": jewellery_accounts,
		"gross_zakatable": round(tot_gross, 2),
		"deductible_liab": round(tot_liab, 2),
		"net_zakatable": round(tot_net, 2),
		"meets_nisab": tot_due > 0,
		"zakaath_due": round(tot_due, 2),
		"paid_fy": paid_fy,
		"remaining_due": remaining_due,
	}


def _add_zakaath_advisory(cards, company, fy_label):
	s = _compute_zakaath_summary(company, fy_label=fy_label)
	if not s or s["net_zakatable"] <= 0:
		return
	prof = s["profile"]
	rows = []
	for owner, b in s["by_person"].items():
		if b["net_zakatable"] <= 0 and b["jewellery_value"] <= 0:
			continue
		if b["liquid"] > 0:
			rows.append({"name": f"{owner} — Bank, Cash & Wallets", "holder": owner, "value": b["liquid"], "c1": "100%", "c1_num": 100, "c2": "", "c2_num": None})
		if b["arb_debt"] > 0:
			rows.append({"name": f"{owner} — Arbitrage & Debt MFs", "holder": owner, "value": b["arb_debt"], "c1": "100%", "c1_num": 100, "c2": "", "c2_num": None})
		if b["equity_zakatable"] > 0:
			rows.append({"name": f"{owner} — Equity MFs & Stocks", "holder": owner, "value": b["equity_zakatable"], "c1": f"{flt(prof['equity_zakatable_pct']):.0f}%", "c1_num": flt(prof["equity_zakatable_pct"]), "c2": "", "c2_num": None})
		if b["gold_coins"] > 0:
			rows.append({"name": f"{owner} — Gold Coins / Gold ETF", "holder": owner, "value": b["gold_coins"], "c1": "100%", "c1_num": 100, "c2": "", "c2_num": None})
		if b["jewellery_value"] > 0:
			rows.append({
				"name": f"{owner} — Personal Jewellery ({b['jewellery_pure_grams']:.1f}g 24K eq.)",
				"holder": owner,
				"value": b["jewellery_included"],
				"c1": "Included" if prof["include_personal_jewellery"] else "Exempt",
				"c1_num": 1 if prof["include_personal_jewellery"] else 0,
				"c2": f"₹{flt(prof['gold_rate_24k']):,.0f}/g",
				"c2_num": flt(prof["gold_rate_24k"]),
			})
		if b["receivables"] > 0:
			rows.append({"name": f"{owner} — Family Receivables (Net)", "holder": owner, "value": b["receivables"], "c1": "100%", "c1_num": 100, "c2": "", "c2_num": None})
		if b["deductible_liab"] > 0:
			rows.append({"name": f"{owner} — Less: Liabilities", "holder": owner, "value": -b["deductible_liab"], "c1": "Short-term" if not prof["deduct_long_term_debt"] else "Incl. Loans", "c1_num": None, "c2": "", "c2_num": None})
		rows.append({
			"name": f"{owner} — Zakaath Due @ 2.5%",
			"holder": owner,
			"value": b["zakaath_due"],
			"c1": f"Net ₹{b['net_zakatable']:,.0f}",
			"c1_num": b["net_zakatable"],
			"c2": "Above Nisab" if b["meets_nisab"] else "Below Nisab",
			"c2_num": 1 if b["meets_nisab"] else 0,
		})

	owner_summary = " · ".join(f"{o}: ₹{b['zakaath_due']:,.0f}" for o, b in s["by_person"].items() if b["zakaath_due"] > 0)
	mehr_txt = f" Deferred Mehr ({flt(prof.get('mehr_tolas')):g} tolas gold) noted." if flt(prof.get("mehr_tolas")) > 0 else ""
	guide_parts = [
		"Per-person Zakaath calculation built automatically from your GL, holdings, and memo jewellery.",
		"Let-out/residential properties are exempt on asset value (only accumulated rental cash counts).",
	]
	if prof.get("mehr_settlement_note"):
		guide_parts.append(f"Deferred Mehr: {prof.get('mehr_settlement_note')}")
	guide_parts.append("Confirm final ruling with your scholar.")
	_add(
		cards,
		f"zakaath_advisor_{fy_label}",
		"info" if s["remaining_due"] <= 0 else "warn",
		"Zakaath",
		f"Zakaath ({fy_label}): ₹{s['remaining_due']:,.0f} remaining ({owner_summary})" if s["remaining_due"] > 0 else f"Zakaath ({fy_label}): Paid in full",
		f"Combined Zakaath due @ 2.5%: ₹{s['zakaath_due']:,.0f} (Nisab: ₹{s['nisab_value']:,.0f} each) · Paid in {fy_label}: ₹{s['paid_fy']:,.0f}.{mehr_txt}",
		action_label="Review Zakaath",
		tab="accounts",
		subtab="accounts-holdings",
		score=68 if s["remaining_due"] > 0 else 35,
		disclaimer=True,
		details={
			"columns": ["Component", "Owner", "Amount", "Rule", "Rate / Note"],
			"rows": rows,
			"total_value": s["net_zakatable"],
			"guide": " ".join(guide_parts),
		},
	)


@frappe.whitelist()
def get_zakaath_profile():
	company, can_write = _resolve_portal_company()
	return {"ok": True, "can_write": can_write, "summary": _compute_zakaath_summary(company)}


@frappe.whitelist(methods=["POST"])
def save_zakaath_profile(profile_json):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	raw = json.loads(profile_json) if isinstance(profile_json, str) else (profile_json or {})
	base = _default_zakaath_profile()
	if isinstance(raw, dict):
		base.update({k: v for k, v in raw.items() if k in base})
	frappe.db.set_default(_zakaath_key(company), json.dumps(base))
	return {"ok": True, "summary": _compute_zakaath_summary(company)}


_PORTAL_ACCOUNT_TYPES = [
	"",
	"Bank",
	"Cash",
	"Receivable",
	"Payable",
	"Income Account",
	"Expense Account",
	"Direct Income",
	"Indirect Income",
	"Direct Expense",
	"Indirect Expense",
	"Fixed Asset",
	"Jewellery",
	"Current Asset",
	"Current Liability",
	"Equity",
	"Tax",
	"Chargeable",
	"Round Off",
]


@frappe.whitelist()
def get_portal_account_meta(account):
	company, can_write = _resolve_portal_company()
	acc_name = str(account or "").strip()
	if not acc_name or not frappe.db.exists("Account", acc_name):
		frappe.throw(_("Account not found."))
	doc = frappe.get_doc("Account", acc_name)
	if doc.company != company:
		frappe.throw(_("Account does not belong to the active company."), frappe.PermissionError)

	parents = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 1, "root_type": doc.root_type},
		fields=["name", "account_name"],
		order_by="name asc",
	)
	members = _load_household_members(company)
	primary = next((m["name"] for m in members if m.get("is_primary")), members[0]["name"])
	prof = _load_zakaath_profile(company)
	aom = prof.get("account_owner_map") or {}
	known = [m["name"] for m in members]
	cur_owner = aom.get(doc.name) or _zakaath_owner_from_account(doc.name, primary, known, prof.get("holder_mappings") or {}, aom)
	has_gl = bool(frappe.db.exists("GL Entry", {"account": doc.name, "is_cancelled": 0}))
	jewel_meta = _load_jewellery_meta(company)
	jm = jewel_meta.get(doc.name) if isinstance(jewel_meta.get(doc.name), dict) else {}
	is_jewel = bool(jm.get("is_jewellery"))

	return {
		"ok": True,
		"can_write": can_write,
		"account": {
			"name": doc.name,
			"account_name": doc.account_name,
			"parent_account": doc.parent_account,
			"root_type": doc.root_type,
			"account_type": "Jewellery" if is_jewel else (doc.account_type or ""),
			"disabled": cint(doc.disabled),
			"has_gl": has_gl,
		},
		"jewellery_meta": {
			"is_jewellery": is_jewel,
			"metal": str(jm.get("metal") or "Gold").strip().title(),
			"total_grams": flt(jm.get("total_grams") or 0),
			"exempt_grams": flt(jm.get("exempt_grams") or 0),
			"purity_karat": flt(jm.get("purity_karat") or 22.0),
			"selling_deduction_pct": flt(jm.get("selling_deduction_pct") or 0.0),
		},
		"parent_options": parents,
		"account_types": _PORTAL_ACCOUNT_TYPES,
		"members": members,
		"primary_owner": primary,
		"current_owner": cur_owner,
	}


@frappe.whitelist(methods=["POST"])
def update_portal_account(
	account,
	new_account_name=None,
	parent_account=None,
	account_type=None,
	owner_member=None,
	disabled=None,
	jewel_metal=None,
	jewel_total_grams=None,
	jewel_exempt_grams=None,
	jewel_karat=None,
	jewel_selling_deduction_pct=None,
):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	acc_name = str(account or "").strip()
	if not acc_name or not frappe.db.exists("Account", acc_name):
		frappe.throw(_("Account not found."))
	doc = frappe.get_doc("Account", acc_name)
	if doc.company != company:
		frappe.throw(_("Account does not belong to the active company."), frappe.PermissionError)

	final_name = doc.name
	changed = False

	if parent_account is not None and str(parent_account).strip() and str(parent_account).strip() != (doc.parent_account or ""):
		p_acc = str(parent_account).strip()
		p_meta = frappe.db.get_value("Account", p_acc, ["company", "is_group", "root_type"], as_dict=True)
		if not p_meta or p_meta.company != company or not cint(p_meta.is_group) or p_meta.root_type != doc.root_type:
			frappe.throw(_("Parent Account must be a group account of the same root type ({0}).").format(doc.root_type))
		doc.parent_account = p_acc
		changed = True

	is_jewel_req = str(account_type or "").strip() == "Jewellery"
	if account_type is not None:
		# ERPNext Account.account_type does not include "Jewellery"; store it in family_jewellery_meta instead
		eff_type = "" if is_jewel_req else str(account_type).strip()
		if eff_type != (doc.account_type or ""):
			doc.account_type = eff_type
			changed = True

	if disabled is not None and cint(disabled) != cint(doc.disabled):
		doc.disabled = cint(disabled)
		changed = True

	if changed:
		doc.save(ignore_permissions=True)

	# Rename if account_name changed
	clean_new = str(new_account_name or "").strip()
	if clean_new and clean_new != (doc.account_name or ""):
		abbr = frappe.db.get_value("Company", company, "abbr") or ""
		target_full = f"{clean_new} - {abbr}" if abbr and not clean_new.endswith(f" - {abbr}") else clean_new
		if target_full != doc.name:
			frappe.db.set_value("Account", doc.name, "account_name", clean_new, update_modified=False)
			final_name = frappe.rename_doc("Account", doc.name, target_full, force=False, show_alert=False)

	# Persist explicit Household Member owner mapping
	if owner_member is not None:
		ow = str(owner_member or "").strip()
		prof = _load_zakaath_profile(company)
		aom = dict(prof.get("account_owner_map") or {})
		if acc_name != final_name and acc_name in aom:
			aom.pop(acc_name, None)
		if ow:
			aom[final_name] = ow
		else:
			aom.pop(final_name, None)
		prof["account_owner_map"] = aom
		frappe.db.set_default(_zakaath_key(company), json.dumps(prof))

	# Persist Jewellery metadata (total grams, exempt wear grams, purity karat)
	if account_type is not None:
		jmeta = _load_jewellery_meta(company)
		if acc_name != final_name and acc_name in jmeta:
			jmeta.pop(acc_name, None)
		if is_jewel_req:
			metal = str(jewel_metal or "Gold").strip().title()
			if metal not in ("Gold", "Silver"):
				metal = "Gold"
			tot_g = max(0.0, flt(jewel_total_grams if jewel_total_grams is not None else 0))
			ex_g = max(0.0, min(tot_g, flt(jewel_exempt_grams if jewel_exempt_grams is not None else 0)))
			karat = max(1.0, flt(jewel_karat if jewel_karat is not None else (925.0 if metal == "Silver" else 22.0)))
			if metal == "Gold":
				karat = min(24.0, karat)
			ded_pct = max(0.0, min(50.0, flt(jewel_selling_deduction_pct if jewel_selling_deduction_pct is not None else 0)))
			jmeta[final_name] = {
				"is_jewellery": True,
				"metal": metal,
				"total_grams": round(tot_g, 2),
				"exempt_grams": round(ex_g, 2),
				"purity_karat": round(karat, 1),
				"selling_deduction_pct": round(ded_pct, 2),
			}
		else:
			jmeta.pop(final_name, None)
		_save_jewellery_meta(company, jmeta)

	frappe.db.commit()
	return {"ok": True, "account": final_name}


def _find_default_pnl_account(company, root_type, preferred_keywords):
	rows = frappe.db.sql(
		"""SELECT name, account_name FROM `tabAccount`
		   WHERE company = %s AND is_group = 0 AND disabled = 0 AND root_type = %s
		   ORDER BY account_name ASC""",
		(company, root_type),
		as_dict=True,
	)
	for kw in preferred_keywords:
		for r in rows:
			if kw in (r.account_name or "").lower():
				return r.name
	return rows[0].name if rows else None


@frappe.whitelist()
def get_jewellery_tx_options():
	company, can_write = _resolve_portal_company()
	accts = frappe.db.sql(
		"""SELECT name, account_name, parent_account, account_type
		   FROM `tabAccount`
		   WHERE company = %s AND is_group = 0 AND disabled = 0
		     AND (
		       account_type IN ('Bank', 'Cash', 'Credit Card')
		       OR parent_account LIKE 'Bank Accounts%%'
		       OR parent_account LIKE 'Cash In Hand%%'
		       OR parent_account LIKE 'Credit Cards%%'
		     )
		   ORDER BY account_name ASC""",
		(company,),
		as_dict=True,
	)
	rates = fetch_metal_market_rates(force=0)
	return {"ok": True, "can_write": can_write, "accounts": accts, "rates": rates}


@frappe.whitelist(methods=["POST"])
def record_jewellery_transaction(
	account,
	action="buy",
	posting_date=None,
	metal="Gold",
	grams=0,
	purity_karat=22,
	selling_deduction_pct=0,
	counter_account=None,
	cash_amount=None,
	is_exempt_wear=0,
	split_making_charges=1,
	note="",
	edit_voucher_no=None,
):
	"""Record (or edit) a Jewellery Buy / Sell / Adjust transaction in weight, purity & selling deduction %."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	acc_name = str(account or "").strip()
	if not acc_name or not frappe.db.exists("Account", {"name": acc_name, "company": company, "is_group": 0}):
		frappe.throw(_("Invalid jewellery account."))

	act = str(action or "buy").strip().lower()
	if act not in ("buy", "sell", "adjust", "opening"):
		frappe.throw(_("Action must be buy, sell, or adjust."))

	wt = max(0.0, flt(grams))
	if wt <= 0:
		frappe.throw(_("Weight (grams) must be greater than zero."))

	metal = str(metal or "Gold").strip().title()
	if metal not in ("Gold", "Silver"):
		metal = "Gold"

	karat = max(1.0, flt(purity_karat or (925.0 if metal == "Silver" else 22.0)))
	if metal == "Gold":
		karat = min(24.0, karat)
		purity_factor = karat / 24.0
	else:
		purity_factor = (karat / 1000.0) if karat > 24 else (karat / 24.0)

	# If editing an existing voucher, cancel/remove the previous entry first
	edit_vno = str(edit_voucher_no or "").strip()
	tx_log = _load_jewellery_tx_log(company)
	if edit_vno:
		if not edit_vno.startswith("JADJ-") and frappe.db.exists("Journal Entry", edit_vno):
			old_je = frappe.get_doc("Journal Entry", edit_vno)
			if old_je.company != company:
				frappe.throw(_("Permission denied."), frappe.PermissionError)
			if old_je.docstatus == 1:
				old_je.flags.ignore_permissions = True
				old_je.cancel()
		tx_log.pop(edit_vno, None)

	rates = fetch_metal_market_rates(force=0)
	rate_per_g = flt(rates.get("gold_24k") or 10000.0) if metal == "Gold" else flt(rates.get("silver_999") or 128.0)
	ded_pct = max(0.0, min(50.0, flt(selling_deduction_pct or 0.0)))
	gross_val = round(wt * purity_factor * rate_per_g, 2)
	net_expected = round(gross_val * max(0.0, 1.0 - ded_pct / 100.0), 2)
	pdate = str(posting_date or frappe.utils.today())[:10]
	voucher_no = None
	saved_cash = 0.0

	if act in ("buy", "sell"):
		c_acc = str(counter_account or "").strip()
		if not c_acc or not frappe.db.exists("Account", {"name": c_acc, "company": company, "is_group": 0}):
			frappe.throw(_("Select a valid Bank / Cash / Card account."))

		exp_acc = _find_default_pnl_account(company, "Expense", ("jewel", "misc", "other expense", "bank charge", "household"))
		inc_acc = _find_default_pnl_account(company, "Income", ("capital", "gain", "other income", "misc"))

		je_rows = []
		if act == "buy":
			total_paid = round(max(0.0, flt(cash_amount if cash_amount not in (None, "") else gross_val)), 2)
			saved_cash = total_paid
			if total_paid <= 0:
				frappe.throw(_("Total paid amount must be greater than zero."))
			if cint(split_making_charges) and exp_acc and total_paid > gross_val + 0.5:
				making_diff = round(total_paid - gross_val, 2)
				je_rows.append({"account": acc_name, "debit_in_account_currency": gross_val, "credit_in_account_currency": 0.0})
				je_rows.append({"account": exp_acc, "debit_in_account_currency": making_diff, "credit_in_account_currency": 0.0})
				je_rows.append({"account": c_acc, "debit_in_account_currency": 0.0, "credit_in_account_currency": total_paid})
			else:
				je_rows.append({"account": acc_name, "debit_in_account_currency": total_paid, "credit_in_account_currency": 0.0})
				je_rows.append({"account": c_acc, "debit_in_account_currency": 0.0, "credit_in_account_currency": total_paid})
			remark = f"Jewellery BUY: {wt:g}g {metal} ({karat:g}) @ Rs {rate_per_g:.2f}/g = Rs {gross_val:,.2f} (paid Rs {total_paid:,.2f}). {note}".strip()
		else:
			received = round(max(0.0, flt(cash_amount if cash_amount not in (None, "") else net_expected)), 2)
			saved_cash = received
			if received <= 0:
				frappe.throw(_("Amount received must be greater than zero."))
			if received < gross_val - 0.5 and exp_acc:
				loss_diff = round(gross_val - received, 2)
				je_rows.append({"account": c_acc, "debit_in_account_currency": received, "credit_in_account_currency": 0.0})
				je_rows.append({"account": exp_acc, "debit_in_account_currency": loss_diff, "credit_in_account_currency": 0.0})
				je_rows.append({"account": acc_name, "debit_in_account_currency": 0.0, "credit_in_account_currency": gross_val})
			elif received > gross_val + 0.5 and inc_acc:
				gain_diff = round(received - gross_val, 2)
				je_rows.append({"account": c_acc, "debit_in_account_currency": received, "credit_in_account_currency": 0.0})
				je_rows.append({"account": acc_name, "debit_in_account_currency": 0.0, "credit_in_account_currency": gross_val})
				je_rows.append({"account": inc_acc, "debit_in_account_currency": 0.0, "credit_in_account_currency": gain_diff})
			else:
				je_rows.append({"account": c_acc, "debit_in_account_currency": received, "credit_in_account_currency": 0.0})
				je_rows.append({"account": acc_name, "debit_in_account_currency": 0.0, "credit_in_account_currency": received})
			remark = f"Jewellery SELL: {wt:g}g {metal} ({karat:g}), ded {ded_pct:g}%, gross Rs {gross_val:,.2f} (received Rs {received:,.2f}). {note}".strip()

		je = frappe.get_doc({
			"doctype": "Journal Entry",
			"voucher_type": "Journal Entry",
			"company": company,
			"posting_date": pdate,
			"title": f"{act.title()} {wt:g}g {metal} — {acc_name}",
			"user_remark": remark[:400],
			"accounts": je_rows,
		})
		je.insert(ignore_permissions=True)
		je.submit()
		voucher_no = je.name
	else:
		import time as _time
		voucher_no = f"JADJ-{int(_time.time() * 1000)}"

	# Save structured transaction log entry and recompute account weights from active history
	tx_log[voucher_no] = {
		"account": acc_name,
		"action": act,
		"posting_date": pdate,
		"metal": metal,
		"grams": round(wt, 2),
		"exempt_grams": round(wt if cint(is_exempt_wear) else 0.0, 2),
		"purity_karat": round(karat, 1),
		"selling_deduction_pct": round(ded_pct, 2),
		"counter_account": str(counter_account or "").strip(),
		"cash_amount": saved_cash,
		"split_making_charges": cint(split_making_charges),
		"is_exempt_wear": cint(is_exempt_wear),
		"note": (note or "").strip()[:240],
	}
	_save_jewellery_tx_log(company, tx_log)
	jmeta = recompute_jewellery_account_weights(company, account=acc_name)
	cur = dict(jmeta.get(acc_name) or {})
	cur.update({"is_jewellery": True, "metal": metal, "purity_karat": round(karat, 1), "selling_deduction_pct": round(ded_pct, 2)})
	jmeta[acc_name] = cur
	_save_jewellery_meta(company, jmeta)
	frappe.db.commit()

	return {
		"ok": True,
		"voucher_no": voucher_no,
		"account": acc_name,
		"jewellery_meta": cur,
		"gross_metal_val": gross_val,
		"net_expected": net_expected,
	}
