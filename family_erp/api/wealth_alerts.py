# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Upgrades 1-4 APIs:
1. Reward Points Tracker (per-card balance, INR value, expiry, earn/redeem/expire log)
2. Lot-level Investment Tracking (Buy/Sell/Dividend lots, FIFO STCG/LTCG, XIRR)
3. Instant Email Alert Parser preview & Alert-vs-Statement dedup stats
4. 1-Click "On Behalf of Owner" paired Family Transaction booking
"""

import json
import uuid

import frappe
from frappe import _
from frappe.utils import flt, getdate, today

from family_erp.api.portal_common import (
	is_clearing_account_name as _is_clearing_account_name,
	locked_update_default_json as _locked_update_default_json,
	resolve_portal_company as _resolve_portal_company,
)
from family_erp.setup.permissions import has_cross_company_property_access


def _rd(key, default):
	raw = frappe.db.get_default(key)
	if not raw:
		return default
	try:
		v = json.loads(raw)
		return v if isinstance(v, type(default)) else default
	except Exception:
		return default


def _wr(key, val):
	frappe.db.set_default(key, json.dumps(val))


# ---------- 1. Credit Card Reward Points Tracker ----------
def _rewards_key(company):
	return f"family_reward_cards::{company}"


@frappe.whitelist()
def get_reward_cards():
	company, can_write = _resolve_portal_company()
	cards = _rd(_rewards_key(company), [])
	tot_pts = 0.0
	tot_val = 0.0
	for c in cards:
		pts = flt(c.get("points"))
		vpp = flt(c.get("value_per_point") or 0.25)
		c["est_value_inr"] = round(pts * vpp, 2)
		tot_pts += pts
		tot_val += c["est_value_inr"]
	return {
		"ok": True,
		"can_write": can_write,
		"cards": sorted(cards, key=lambda x: -flt(x.get("est_value_inr"))),
		"total_points": round(tot_pts, 1),
		"total_value_inr": round(tot_val, 2),
	}


@frappe.whitelist(methods=["POST"])
def save_reward_card(card_json):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	d = json.loads(card_json) if isinstance(card_json, str) else (card_json or {})
	name = str(d.get("name") or "").strip()
	if not name:
		frappe.throw(_("Card name is required."))
	cid = str(d.get("id") or "").strip() or uuid.uuid4().hex[:10]
	entry_holder = {}

	def _updater(cur):
		cards = cur if isinstance(cur, list) else []
		existing = next((x for x in cards if x.get("id") == cid), None)
		entry = {
			"id": cid,
			"name": name[:60],
			"program": str(d.get("program") or "Reward Points")[:40],
			"points": round(max(0.0, flt(d.get("points"))), 1),
			"value_per_point": round(max(0.01, flt(d.get("value_per_point") or 0.25)), 4),
			"expiry_date": str(d.get("expiry_date") or "")[:10],
			"history": (existing.get("history") if existing else []) or [],
		}
		if existing:
			cards[cards.index(existing)] = entry
		else:
			cards.append(entry)
		entry_holder["card"] = entry
		return cards

	_locked_update_default_json(_rewards_key(company), _updater, default=[])
	return {"ok": True, "card": entry_holder["card"]}


@frappe.whitelist(methods=["POST"])
def log_reward_points(card_id, delta, entry_type="earn", note=""):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	raw_d = abs(flt(delta))
	etype = str(entry_type or "earn").lower()
	if etype not in ("earn", "redeem", "expire"):
		frappe.throw(_("Invalid reward entry type."))
	signed = raw_d if etype == "earn" else -raw_d
	target_id = str(card_id or "").strip()
	updated_holder = {}

	def _updater(cur):
		cards = cur if isinstance(cur, list) else []
		card = next((x for x in cards if x.get("id") == target_id), None)
		if not card:
			frappe.throw(_("Reward card not found."), frappe.DoesNotExistError)
		card["points"] = round(max(0.0, flt(card.get("points")) + signed), 1)
		hist = card.setdefault("history", [])
		hist.insert(0, {"date": str(today()), "type": etype, "delta": round(signed, 1), "note": str(note or "")[:80]})
		card["history"] = hist[:20]
		updated_holder["card"] = card
		return cards

	_locked_update_default_json(_rewards_key(company), _updater, default=[])
	return {"ok": True, "card": updated_holder["card"]}


@frappe.whitelist(methods=["POST"])
def delete_reward_card(card_id):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	target_id = str(card_id or "").strip()
	_locked_update_default_json(
		_rewards_key(company),
		lambda cur: [x for x in (cur if isinstance(cur, list) else []) if x.get("id") != target_id],
		default=[],
	)
	return {"ok": True}


# ---------- 2. Lot-Level Investment Tracking, FIFO STCG/LTCG & XIRR ----------
def _lots_key(company):
	return f"family_investment_lots::{company}"


def compute_xirr(cashflows):
	"""Compute annualized XIRR % from list of (date_obj, amount) using Newton-Raphson with bisection fallback.
	Negative amounts = buys/outflows; positive = sells/dividends/current valuation.
	"""
	if not cashflows or len(cashflows) < 2:
		return None
	cfs = sorted(cashflows, key=lambda x: x[0])
	if not (any(a < 0 for _, a in cfs) and any(a > 0 for _, a in cfs)):
		return None
	d0 = cfs[0][0]
	years = [((d - d0).days / 365.0) for d, _ in cfs]
	if max(years) <= 0:
		return None
	amts = [a for _, a in cfs]

	def _npv(r):
		return sum(a / ((1.0 + r) ** t) for t, a in zip(years, amts))

	rate = 0.12
	converged = False
	for _ in range(80):
		npv = 0.0
		dnpv = 0.0
		for t, a in zip(years, amts):
			denom = (1.0 + rate) ** t
			if denom <= 0:
				break
			npv += a / denom
			dnpv -= t * a / (denom * (1.0 + rate))
		if abs(dnpv) < 1e-10:
			break
		new_rate = rate - (npv / dnpv)
		if new_rate <= -0.99 or new_rate > 10.0:
			break
		if abs(new_rate - rate) < 1e-6:
			rate = new_rate
			converged = True
			break
		rate = new_rate

	if converged and abs(_npv(rate)) < 1e-2:
		return round(rate * 100.0, 2)

	# Bisection fallback for steep/multi-lot cashflows
	lo, hi = -0.95, 5.0
	f_lo, f_hi = _npv(lo), _npv(hi)
	if f_lo * f_hi > 0:
		return None
	for _ in range(100):
		mid = (lo + hi) / 2.0
		f_mid = _npv(mid)
		if abs(f_mid) < 1e-6 or (hi - lo) < 1e-6:
			return round(mid * 100.0, 2)
		if f_lo * f_mid <= 0:
			hi, f_hi = mid, f_mid
		else:
			lo, f_lo = mid, f_mid
	return round(((lo + hi) / 2.0) * 100.0, 2)


def _fy_for_date(dt_str):
	try:
		d = getdate(dt_str)
		y = d.year if d.month >= 4 else d.year - 1
		return f"FY {y}-{str(y + 1)[-2:]}"
	except Exception:
		return ""


def compute_fifo_gains(lots, fy_filter=None):
	"""Compute FIFO realized STCG (<=365d) vs LTCG (>365d) and total dividends from lots.

	When `fy_filter` (e.g. 'FY 2025-26') is given, FIFO queues still process all prior Buy lots
	so pre-FY acquisitions match correctly, while only realized Sell/Dividend events inside
	`fy_filter` are accumulated.
	"""
	ordered = sorted(
		lots,
		key=lambda x: (str(x.get("date") or ""), 0 if str(x.get("lot_type") or "Buy").title() == "Buy" else 1),
	)
	buy_queues = {}
	stcg = 0.0
	ltcg = 0.0
	dividends = 0.0
	fy_norm = str(fy_filter or "").strip()
	for l in ordered:
		sym = str(l.get("symbol") or "").strip().upper()
		tp = str(l.get("lot_type") or "Buy").title()
		qty = max(0.0, flt(l.get("units")))
		price = max(0.0, flt(l.get("price")))
		amt = flt(l.get("amount")) or (qty * price)
		dt = getdate(l.get("date") or today())
		ev_fy = _fy_for_date(dt)
		if tp == "Dividend":
			if not fy_norm or ev_fy == fy_norm:
				dividends += amt
		elif tp == "Buy":
			eff_price = price if price > 0 else (amt / qty if qty > 0 else 0.0)
			buy_queues.setdefault(sym, []).append([qty, eff_price, dt])
		elif tp == "Sell":
			eff_price = price if price > 0 else (amt / qty if qty > 0 else 0.0)
			rem = qty
			q = buy_queues.get(sym, [])
			while rem > 1e-6 and q:
				b_qty, b_price, b_dt = q[0]
				take = min(rem, b_qty)
				gain = take * (eff_price - b_price)
				held_days = (dt - b_dt).days
				if not fy_norm or ev_fy == fy_norm:
					if held_days > 365:
						ltcg += gain
					else:
						stcg += gain
				rem -= take
				if b_qty - take <= 1e-6:
					q.pop(0)
				else:
					q[0][0] = b_qty - take
	return {
		"stcg": round(stcg, 2),
		"ltcg": round(ltcg, 2),
		"total_realized": round(stcg + ltcg, 2),
		"dividends": round(dividends, 2),
	}


@frappe.whitelist()
def get_portfolio_analytics(holder=None, fy=None):
	company, can_write = _resolve_portal_company()
	all_lots = _rd(_lots_key(company), [])
	holdings = _rd(f"family_holdings::{company}", [])

	holders = sorted({str(l.get("holder") or "").strip() for l in all_lots if str(l.get("holder") or "").strip()})
	fy_options = sorted(
		{_fy_for_date(l.get("date")) for l in all_lots if l.get("date")},
		reverse=True,
	)

	h_filter = str(holder or "").strip()
	fy_filter = str(fy or "").strip()
	holder_lots = [
		l for l in all_lots
		if not h_filter or str(l.get("holder") or "").strip().lower() == h_filter.lower()
	]
	visible_lots = [
		l for l in holder_lots
		if not fy_filter or _fy_for_date(l.get("date")) == fy_filter
	]

	lot_symbols = {str(l.get("symbol") or "").strip().upper() for l in holder_lots if str(l.get("symbol") or "").strip()}
	holding_symbols = {
		str(h.get("name") or "").strip().upper()
		for h in holdings
		if isinstance(h, dict) and str(h.get("name") or "").strip()
	}
	matched_symbols = lot_symbols & holding_symbols
	if h_filter:
		matched_cur_val = sum(
			flt(h.get("current_value"))
			for h in holdings
			if isinstance(h, dict)
			and str(h.get("name") or "").strip().upper() in matched_symbols
			and (not h.get("holder") or str(h.get("holder") or "").strip().lower() == h_filter.lower())
		)
	else:
		matched_cur_val = sum(
			flt(h.get("current_value"))
			for h in holdings
			if isinstance(h, dict) and str(h.get("name") or "").strip().upper() in matched_symbols
		)
	total_holdings_val = sum(flt(h.get("current_value")) for h in holdings if isinstance(h, dict))
	# Run FIFO across full holder_lots so pre-FY Buy lots match FY Sell lots accurately
	fifo = compute_fifo_gains(holder_lots, fy_filter=fy_filter or None)

	cfs = []
	for l in holder_lots:
		sym = str(l.get("symbol") or "").strip().upper()
		if matched_symbols and sym not in matched_symbols:
			continue
		tp = str(l.get("lot_type") or "Buy").title()
		amt = flt(l.get("amount")) or (flt(l.get("units")) * flt(l.get("price")))
		dt = getdate(l.get("date") or today())
		if tp == "Buy":
			cfs.append((dt, -abs(amt)))
		else:
			cfs.append((dt, abs(amt)))
	if matched_cur_val > 0 and cfs:
		cfs.append((getdate(today()), matched_cur_val))
	xirr_pct = compute_xirr(cfs) if matched_symbols else None

	return {
		"ok": True,
		"can_write": can_write,
		"lots": sorted(visible_lots, key=lambda x: str(x.get("date") or ""), reverse=True)[:500],
		"total_lots": len(visible_lots),
		"holders": holders,
		"fy_options": fy_options,
		"selected_holder": h_filter,
		"selected_fy": fy_filter,
		"current_holdings_value": round(total_holdings_val, 2),
		"matched_holdings_value": round(matched_cur_val, 2),
		"xirr_pct": xirr_pct,
		**fifo,
	}


@frappe.whitelist(methods=["POST"])
def save_investment_lot(lot_json):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	import math

	try:
		d = json.loads(lot_json) if isinstance(lot_json, str) else (lot_json or {})
	except (ValueError, TypeError):
		frappe.throw(_("Invalid lot_json payload."), frappe.ValidationError)
	if not isinstance(d, dict):
		frappe.throw(_("lot_json must be a JSON object."), frappe.ValidationError)
	sym = str(d.get("symbol") or "").strip()
	if not sym:
		frappe.throw(_("Security / Scheme name is required."))
	raw_units = flt(d.get("units"))
	raw_price = flt(d.get("price"))
	raw_amt = flt(d.get("amount"))
	if not all(math.isfinite(x) for x in (raw_units, raw_price, raw_amt)):
		frappe.throw(_("Lot numeric fields must be finite numbers."), frappe.ValidationError)
	units = round(max(0.0, raw_units), 4)
	price = round(max(0.0, raw_price), 4)
	amt = round(max(0.0, raw_amt) or (units * price), 2)
	if price <= 0 and units > 0 and amt > 0:
		price = round(amt / units, 4)
	lot_type = str(d.get("lot_type") or "Buy").title()
	if lot_type not in ("Buy", "Sell", "Dividend"):
		frappe.throw(_("Invalid lot type."))
	lot_date = str(getdate(d.get("date") or today()))
	entry = {
		"id": str(d.get("id") or "").strip() or uuid.uuid4().hex[:10],
		"date": lot_date,
		"symbol": sym[:60],
		"holder": str(d.get("holder") or "").strip()[:40],
		"lot_type": lot_type,
		"units": units,
		"price": price,
		"amount": amt,
		"notes": str(d.get("notes") or "")[:120],
	}

	def _updater(cur):
		lots = cur if isinstance(cur, list) else []
		idx = next((i for i, x in enumerate(lots) if x.get("id") == entry["id"]), None)
		if idx is not None:
			lots[idx] = entry
		else:
			lots.append(entry)
		return lots

	_locked_update_default_json(_lots_key(company), _updater, default=[])
	return {"ok": True, "lot": entry}


@frappe.whitelist(methods=["POST"])
def delete_investment_lot(lot_id):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	target_id = str(lot_id or "").strip()
	_locked_update_default_json(
		_lots_key(company),
		lambda cur: [x for x in (cur if isinstance(cur, list) else []) if x.get("id") != target_id],
		default=[],
	)
	return {"ok": True}


# ---------- 3. Alert Parser Tester & Alert-vs-Statement Dedup Stats ----------
@frappe.whitelist()
def preview_tx_alert_parse(subject="", body="", from_address=""):
	company, _can_write = _resolve_portal_company()
	from family_erp.tasks.parsers.tx_alerts import parse_tx_alert_email
	parsed = parse_tx_alert_email(subject=subject, body=body, from_address=from_address, received_on=str(today()))
	if not parsed:
		return {"ok": False, "message": "Email did not look like a debit/credit/UPI transaction alert."}
	ref_exists_in_logs = False
	if parsed.get("reference_no"):
		ref_exists_in_logs = bool(
			frappe.db.sql(
				"""SELECT 1 FROM `tabStatement Staged Row` sr
				   INNER JOIN `tabEmail Statement Log` l ON l.name = sr.parent
				   WHERE l.company = %s AND sr.reference_no = %s LIMIT 1""",
				(company, parsed["reference_no"]),
			)
		)
	return {"ok": True, "parsed": parsed, "ref_exists_in_logs": ref_exists_in_logs}


@frappe.whitelist()
def get_alert_vs_statement_stats():
	company, _can_write = _resolve_portal_company()
	alert_rows = frappe.db.sql(
		"""SELECT COUNT(*) FROM `tabStatement Staged Row` sr
		   INNER JOIN `tabEmail Statement Log` l ON l.name = sr.parent
		   WHERE l.company = %s AND COALESCE(sr.notes, '') LIKE 'Alert:%%'""",
		(company,),
	)[0][0]
	dedup_by_alert = frappe.db.sql(
		"""SELECT COUNT(*) FROM `tabStatement Staged Row` sr
		   INNER JOIN `tabEmail Statement Log` l ON l.name = sr.parent
		   WHERE l.company = %s AND COALESCE(sr.notes, '') LIKE 'Already captured by email alert%%'""",
		(company,),
	)[0][0]
	return {"ok": True, "alert_rows": int(alert_rows or 0), "stmt_deduped_by_alert": int(dedup_by_alert or 0)}


# ---------- 4. 1-Click "On Behalf of Owner" Paired Family Transaction ----------
@frappe.whitelist(methods=["POST"])
def record_on_behalf_family_due(owner_company, amount, description, transaction_type="Expense Paid on Behalf", posting_date=None, funding_account=None):
	"""Book a paired inter-company Family Transaction between the primary company and another family owner."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	if not has_cross_company_property_access(frappe.session.user, company=owner_company):
		frappe.throw(_("Cross-company access is required to book inter-company dues."), frappe.PermissionError)
	from family_erp.utils.family_group import get_family_group_for_company, get_group_companies, get_group_primary_company

	settings_primary = get_group_primary_company(company)
	if settings_primary and company != settings_primary:
		frappe.throw(_("Inter-company dues must be booked from the primary company ({0}).").format(settings_primary), frappe.PermissionError)
	valid_types = ("Expense Paid on Behalf", "Settlement Received", "Advance Given", "Refund on Behalf")
	if transaction_type not in valid_types:
		frappe.throw(_("Invalid Family Transaction type."))
	target_owner = str(owner_company or "").strip()
	if not target_owner or target_owner == company:
		frappe.throw(_("Select a different family owner company."))
	if not frappe.db.exists("Company", target_owner):
		frappe.throw(_("Company '{0}' does not exist.").format(target_owner))
	fg = get_family_group_for_company(company)
	if fg and target_owner not in get_group_companies(fg):
		frappe.throw(_("Company '{0}' does not belong to your Family Group.").format(target_owner), frappe.PermissionError)
	amt = round(flt(amount), 2)
	if amt <= 0:
		frappe.throw(_("Amount must be greater than zero."))

	# Validate explicit funding_account or fall back to Company defaults / ordered Bank/Cash lookup
	funding_acct = str(funding_account or "").strip() or None
	if funding_acct:
		acc_info = frappe.db.get_value(
			"Account",
			funding_acct,
			["company", "is_group", "disabled", "account_type", "account_name"],
			as_dict=True,
		)
		if (
			not acc_info
			or acc_info.company != company
			or acc_info.is_group
			or acc_info.disabled
			or acc_info.account_type not in ("Bank", "Cash")
			or _is_clearing_account_name(acc_info.account_name or funding_acct)
		):
			frappe.throw(_("Select a valid active Bank/Cash funding account in {0}.").format(company))
	else:
		default_bank = frappe.db.get_value("Company", company, "default_bank_account")
		default_cash = frappe.db.get_value("Company", company, "default_cash_account")
		for cand in (default_bank, default_cash):
			if not cand:
				continue
			cand_meta = frappe.db.get_value(
				"Account",
				cand,
				["name", "account_name", "company", "is_group", "disabled", "account_type"],
				as_dict=True,
			)
			if (
				cand_meta
				and cand_meta.company == company
				and not cand_meta.is_group
				and not cand_meta.disabled
				and cand_meta.account_type in ("Bank", "Cash")
				and not _is_clearing_account_name(cand_meta.account_name)
			):
				funding_acct = cand
				break
	if not funding_acct:
		for a in frappe.get_all(
			"Account",
			filters={"company": company, "is_group": 0, "disabled": 0, "account_type": ["in", ["Bank", "Cash"]]},
			fields=["name", "account_name"],
			order_by="name asc",
		):
			if not _is_clearing_account_name(a.account_name):
				funding_acct = a.name
				break
	if not funding_acct:
		frappe.throw(_("No Bank/Cash funding account found for {0}.").format(company))

	prev_user = frappe.session.user
	try:
		frappe.set_user("Administrator")
		ft = frappe.get_doc({
			"doctype": "Family Transaction",
			"posting_date": str(posting_date or today())[:10],
			"transaction_type": transaction_type,
			"primary_company": company,
			"funding_account": funding_acct,
			"family_company": target_owner,
			"amount": amt,
			"description": str(description or f"On behalf of {target_owner}")[:140],
		})
		ft.flags.ignore_permissions = True
		ft.insert()
		ft.submit()
		return {"ok": True, "family_transaction": ft.name, "amount": amt, "owner_company": target_owner}
	finally:
		frappe.set_user(prev_user)
