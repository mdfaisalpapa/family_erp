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


@frappe.whitelist()
def get_loans():
	"""Return saved loans with live EMI amortization metrics and 24(b) home loan interest estimate."""
	company, can_write = _resolve_portal_company()
	loans = _read_loans(company)
	enriched = []
	total_bal = 0.0
	total_emi = 0.0
	est_24b = 0.0
	for ln in loans:
		m = _calc_emi_metrics(ln.get("principal"), ln.get("annual_rate"), ln.get("emi"), ln.get("remaining_months"))
		item = {**ln, **m}
		enriched.append(item)
		total_bal += flt(ln.get("principal"))
		total_emi += m["emi"]
		if (ln.get("loan_type") or "").lower() == "home loan":
			est_24b += m["next_interest"] * min(12, m["months_left"])
	return {
		"ok": True,
		"can_write": can_write,
		"loans": enriched,
		"total_balance": round(total_bal, 2),
		"total_monthly_emi": round(total_emi, 2),
		"est_annual_24b_interest": round(est_24b, 2),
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
	ln = next((x for x in _read_loans(company) if x.get("id") == str(loan_id or "").strip()), None)
	if not ln:
		frappe.throw(_("Loan not found."), frappe.DoesNotExistError)
	prepay = max(0.0, flt(prepay_amount))
	base = _calc_emi_metrics(ln.get("principal"), ln.get("annual_rate"), ln.get("emi"), ln.get("remaining_months"))
	new_p = max(0.0, flt(ln.get("principal")) - prepay)
	after = _calc_emi_metrics(new_p, ln.get("annual_rate"), base["emi"], ln.get("remaining_months"))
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
		if not code or units <= 0:
			continue
		try:
			with urllib.request.urlopen(f"https://api.mfapi.in/mf/{urllib.parse.quote(code)}/latest", timeout=6) as resp:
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
