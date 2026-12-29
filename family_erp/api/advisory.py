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


def _add(cards, aid, severity, category, title, message, action_label="", tab="", subtab="", score=50, disclaimer=False):
	cards.append({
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
	})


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


@frappe.whitelist()
def get_home_advisories(tax_regime=None):
	"""Return prioritized, dismissible Smart Advisory cards for the active portal company."""
	company, can_write = _resolve_portal_company()
	t_d = getdate(today())
	fy_label, _fy_start, _fy_end = _current_fy(t_d)
	is_q4 = t_d.month in (1, 2, 3)

	saved_regime = (frappe.db.get_default(_regime_key(company)) or "New").strip().title()
	regime = str(tax_regime or saved_regime or "New").strip().title()
	if regime not in ("New", "Old"):
		regime = "New"

	dismissed = _load_active_dismissals(company)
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
				_add(
					cards,
					f"ltcg_112a_{fy_label}_{holder.lower()}",
					"warn" if is_q4 else "info",
					"Tax",
					f"{holder}: ₹{rem:,.0f} of ₹1.25L LTCG exemption left ({fy_label})",
					f"Each PAN gets ₹1.25L tax-free Equity LTCG u/s 112A. Used in {fy_label}: ₹{eq_ltcg:,.0f}. Harvest & rebuy eligible >12-mo equity/MF lots before 31 Mar.",
					action_label="View Lots",
					tab="accounts",
					subtab="accounts-holdings",
					score=90 if is_q4 else 72,
					disclaimer=True,
				)
	except Exception:
		frappe.logger("family_erp").warning(f"Advisory LTCG check failed: {frappe.get_traceback()}")

	# 3. Tax Regime Comparison (New vs Old) + Section 80C / 80D / 80CCD(1B) Headroom
	try:
		from family_erp.api.strategic import get_indian_tax_pack

		tp = get_indian_tax_pack(fy=fy_label)
		if tp and tp.get("ok"):
			reg_cmp = _compute_regime_advice(tp)
			if reg_cmp:
				rec = reg_cmp["recommended"]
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

	# 4. Idle Savings Cash Alert (> ₹3,00,000 in a single non-clearing Bank account)
	try:
		bank_rows = frappe.db.sql(
			"""SELECT acc.name, acc.account_name, ROUND(SUM(gle.debit - gle.credit), 2) AS bal
			   FROM `tabGL Entry` gle
			   INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company = %s AND gle.is_cancelled = 0
			     AND acc.account_type = 'Bank' AND acc.is_group = 0 AND acc.disabled = 0
			   GROUP BY acc.name, acc.account_name
			   HAVING bal >= 300000
			   ORDER BY bal DESC
			   LIMIT 2""",
			(company,),
			as_dict=True,
		)
		for b in bank_rows:
			if _is_clearing_account_name(b.account_name or b.name):
				continue
			short = str(b.account_name or b.name).replace("Bank - ", "").strip()
			_add(
				cards,
				f"idle_cash_{b.name}",
				"info",
				"Cash Yield",
				f"Idle cash in {short}: ₹{flt(b.bal):,.0f}",
				"Beyond your emergency buffer, excess savings (~3%) may earn better post-tax yield in an Arbitrage fund, Liquid fund, or FD.",
				action_label="View Accounts",
				tab="accounts",
				subtab="accounts-all",
				score=58,
			)
	except Exception:
		pass

	# 5. Credit Card Utilization (>30%) & Due Soon (<=5d)
	try:
		from family_erp.api.planning import get_credit_card_cycles

		cc_data = get_credit_card_cycles(company=company) or {}
		cc_cfg = json.loads(frappe.db.get_default(f"family_cc_settings::{company}") or "{}")
		for card in cc_data.get("cards") or []:
			acct = card.get("account") or ""
			lim = flt((cc_cfg.get(acct) or {}).get("credit_limit") or card.get("credit_limit") or 0)
			owed = flt(card.get("current_owed") or 0)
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

		ln_res = get_loans() or {}
		high_loans = [
			l for l in (ln_res.get("loans") or [])
			if flt(l.get("current_balance")) > 50000 and flt(l.get("annual_rate") or l.get("implied_rate")) >= 8.5
		]
		if high_loans:
			top_ln = max(high_loans, key=lambda x: flt(x.get("annual_rate") or x.get("implied_rate")))
			roi = flt(top_ln.get("annual_rate") or top_ln.get("implied_rate"))
			bal = flt(top_ln.get("current_balance"))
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

		dues = (get_upcoming_due(days=7, company=company) or {}).get("items") or []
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
