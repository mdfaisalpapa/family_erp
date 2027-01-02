# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Final optional extras: Financial Ratios & Liquidity Strip, Zerodha/CAMS/KFintech CSV Portfolio Importer, SMTP Status Check, and GyFTR Voucher Account Mapping."""

import csv
import io
import json
import uuid

import frappe
from frappe import _
from frappe.utils import flt, getdate, today

from family_erp.api.portal_common import (
	LIQUID_ACCOUNT_NOT_CLEARING_SQL,
	locked_update_default_json as _locked_update_default_json,
	resolve_portal_company as _resolve_portal_company,
)
from family_erp.setup.permissions import has_cross_company_property_access


# ---------- 1. Ratio & Liquidity Strip ----------
@frappe.whitelist()
def get_financial_ratios():
	"""Compute Tally/Monarch-style household ratios: Emergency Fund Months, Debt-to-Asset, FY Savings Rate, Rent Collection %."""
	company, _can_write = _resolve_portal_company()
	t = getdate(today())
	fy_start_yr = t.year if t.month >= 4 else t.year - 1
	fy_start = f"{fy_start_yr}-04-01"

	liq = flt(
		frappe.db.sql(
			f"""SELECT COALESCE(SUM(gle.debit - gle.credit), 0)
			    FROM `tabGL Entry` gle INNER JOIN `tabAccount` acc ON acc.name = gle.account
			    WHERE gle.company = %s AND gle.is_cancelled = 0
			      AND acc.account_type IN ('Bank', 'Cash') AND acc.is_group = 0
			      AND {LIQUID_ACCOUNT_NOT_CLEARING_SQL}""",
			(company,),
		)[0][0]
	)

	nw_rows = frappe.db.sql(
		"""SELECT acc.root_type, COALESCE(SUM(gle.debit - gle.credit), 0) AS net
		   FROM `tabGL Entry` gle INNER JOIN `tabAccount` acc ON acc.name = gle.account
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND acc.root_type IN ('Asset', 'Liability')
		   GROUP BY acc.root_type""",
		(company,),
		as_dict=True,
	)
	ledger_assets = sum(flt(r.net) for r in nw_rows if r.root_type == "Asset")
	liabilities = sum(-flt(r.net) for r in nw_rows if r.root_type == "Liability")

	# Include manual holdings (exclude linked_account items already counted in ledger_assets)
	try:
		holdings = json.loads(frappe.db.get_default(f"family_holdings::{company}") or "[]")
		holdings_val = sum(
			flt(h.get("current_value"))
			for h in holdings
			if isinstance(h, dict) and not str(h.get("linked_account") or "").strip()
		)
	except Exception:
		holdings_val = 0.0
	total_assets = max(0.0, ledger_assets + holdings_val)

	# FY Income & Expense
	ie_rows = frappe.db.sql(
		"""SELECT acc.root_type,
		          SUM(gle.credit - gle.debit) AS cr_net,
		          SUM(gle.debit - gle.credit) AS dr_net
		   FROM `tabGL Entry` gle INNER JOIN `tabAccount` acc ON acc.name = gle.account
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND gle.voucher_type != 'Period Closing Voucher'
		     AND gle.posting_date >= %s AND acc.root_type IN ('Income', 'Expense')
		   GROUP BY acc.root_type""",
		(company, fy_start),
		as_dict=True,
	)
	fy_inc = sum(flt(r.cr_net) for r in ie_rows if r.root_type == "Income")
	fy_exp = sum(flt(r.dr_net) for r in ie_rows if r.root_type == "Expense")
	savings_rate = round(((fy_inc - fy_exp) / fy_inc) * 100.0, 1) if fy_inc > 0 else 0.0

	# Monthly burn rate from predict_monthly_expense (uses median excluding user's one-off exclusions)
	from family_erp.api.planning import predict_monthly_expense
	pred = predict_monthly_expense(6)
	monthly_burn = flt(pred.get("median_monthly") or 0) or (fy_exp / max(1, (t.month - 3 if t.month >= 4 else t.month + 9)))
	emergency_months = round(liq / monthly_burn, 1) if monthly_burn > 0 else 0.0

	debt_to_asset = round((max(0.0, liabilities) / total_assets) * 100.0, 1) if total_assets > 0 else 0.0

	# Rent Collection Efficiency (scoped to active company)
	bill_where = ["tmb.docstatus = 1", "tmb.owner_company = %s"]
	bill_params = [company]
	rent_agg = frappe.db.sql(
		f"""SELECT COALESCE(SUM(tmb.total_amount), 0) AS billed,
		           COALESCE(SUM(CASE WHEN si.docstatus = 1 THEN COALESCE(si.outstanding_amount, 0) ELSE 0 END), 0) AS unpaid
		    FROM `tabTenant Monthly Bill` tmb
		    LEFT JOIN `tabSales Invoice` si ON si.name = tmb.sales_invoice
		    WHERE {' AND '.join(bill_where)}""",
		tuple(bill_params),
		as_dict=True,
	)[0]
	billed = flt(rent_agg.billed)
	unpaid = flt(rent_agg.unpaid)
	rent_efficiency = round(((billed - unpaid) / billed) * 100.0, 1) if billed > 0 else 100.0

	# Monthly Lease Run-Rate
	lease_filters = {"status": "Active", "owner_company": company}
	leases = frappe.get_list("Lease Agreement", filters=lease_filters, fields=["monthly_rent"], limit_page_length=500)
	monthly_rent_run_rate = round(sum(flt(l.monthly_rent) for l in leases), 2)

	return {
		"ok": True,
		"company": company,
		"emergency_fund_months": emergency_months,
		"monthly_burn_basis": round(monthly_burn, 2),
		"debt_to_asset_pct": debt_to_asset,
		"fy_savings_rate_pct": savings_rate,
		"rent_collection_pct": rent_efficiency,
		"rent_billed": round(billed, 2),
		"rent_unpaid": round(unpaid, 2),
		"monthly_rent_run_rate": monthly_rent_run_rate,
	}


# ---------- 2. Zerodha / CAMS / KFintech CSV Portfolio Importer ----------
@frappe.whitelist(methods=["POST"])
def import_holdings_csv(csv_text, asset_class_hint="Stocks"):
	"""Import holdings from Zerodha / CAMS / KFintech / generic CSV into manual holdings (DefaultValue)."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	raw = str(csv_text or "").strip()
	if not raw:
		frappe.throw(_("CSV content is empty."))

	# Skip Groww / broker summary preambles (find first row containing recognizable holding headers)
	all_lines = raw.splitlines()
	hdr_idx = 0
	for idx, ln in enumerate(all_lines[:25]):
		low_ln = ln.lower()
		if any(k in low_ln for k in ("isin", "stock name", "instrument", "scheme name", "security", "symbol")):
			if "," in ln or "\t" in ln:
				hdr_idx = idx
				break
	csv_body = "\n".join(all_lines[hdr_idx:])
	reader = csv.DictReader(io.StringIO(csv_body))
	if not reader.fieldnames:
		frappe.throw(_("Could not detect CSV headers."))

	def _pick(row, candidates):
		norm = {str(k or "").strip().lower(): v for k, v in row.items()}
		for c in candidates:
			if c in norm and str(norm[c] or "").strip() != "":
				return str(norm[c]).strip()
		for c in candidates:
			for k, v in norm.items():
				if c in k and str(v or "").strip() != "":
					return str(v).strip()
		return ""

	def _num(s):
		try:
			return flt(str(s or "0").replace(",", "").replace("₹", "").strip())
		except Exception:
			return 0.0

	key = f"family_holdings::{company}"
	parsed_rows = []
	for row in reader:
		name = _pick(row, ["stock name", "instrument", "symbol", "scheme name", "scheme", "fund name", "security", "name"])
		if not name:
			continue
		isin = _pick(row, ["isin", "isin code", "isin number"]).upper()
		qty = _num(_pick(row, ["qty", "quantity", "units", "balance units"]))
		avg_cost = _num(_pick(row, ["average buy price", "avg. cost", "avg cost", "average cost", "cost price", "buy avg"]))
		cost_total = _num(_pick(row, ["buy value", "invested", "cost basis", "cost value", "purchase value", "invested value"]))
		cur_val = _num(_pick(row, ["closing value", "cur. val", "current value", "market value", "valuation"]))
		ltp = _num(_pick(row, ["closing price", "ltp", "nav", "last price"]))
		if cur_val < 0 or cost_total < 0:
			frappe.throw(_("Negative value found for holding '{0}' in CSV.").format(name), frappe.ValidationError)
		if cur_val <= 0 and qty > 0 and ltp > 0:
			cur_val = qty * ltp
		if cost_total <= 0 and qty > 0 and avg_cost > 0:
			cost_total = qty * avg_cost
		if cur_val <= 0 and cost_total <= 0:
			continue

		cls = asset_class_hint
		low_n = name.lower()
		if any(k in low_n for k in ("fund", "direct", "growth", "idcw", "nifty", "flexi", "midcap", "smallcap")):
			cls = "Mutual Fund"
		elif any(k in low_n for k in ("sgb", "gold", "bees")):
			cls = "Gold / SGB"
		parsed_rows.append((name[:80], isin, cls, cost_total, cur_val, qty))

	# Aggregate duplicate-named/ISIN rows inside the uploaded CSV so none overwrite each other
	aggregated = {}
	for name, isin, cls, cost_total, cur_val, qty in parsed_rows:
		lk = f"isin:{isin}" if isin else name.lower()
		if lk in aggregated:
			aggregated[lk]["cost_basis"] += cost_total
			aggregated[lk]["current_value"] += cur_val
			aggregated[lk]["units"] += max(0.0, qty)
		else:
			aggregated[lk] = {
				"id": uuid.uuid4().hex[:10],
				"name": name,
				"isin": isin,
				"asset_class": cls,
				"institution": "CSV Import",
				"cost_basis": cost_total,
				"current_value": cur_val,
				"units": max(0.0, qty),
				"updated_on": str(today()),
				"notes": "Imported from CSV",
			}

	stats = {"added": 0, "updated": 0, "total": 0}

	def _merge(cur):
		items = cur if isinstance(cur, list) else []
		by_name = {str(x.get("name") or "").strip().lower(): i for i, x in enumerate(items)}
		by_isin = {str(x.get("isin") or "").strip().upper(): i for i, x in enumerate(items) if str(x.get("isin") or "").strip()}
		for lk, entry in aggregated.items():
			entry["cost_basis"] = round(entry["cost_basis"], 2)
			entry["current_value"] = round(entry["current_value"], 2)
			entry["units"] = round(entry["units"], 4) if entry["units"] > 0 else 0
			isin_key = str(entry.get("isin") or "").strip().upper()
			idx = by_isin.get(isin_key) if isin_key and isin_key in by_isin else by_name.get(str(entry.get("name") or "").strip().lower())
			if idx is not None:
				prev = items[idx] if isinstance(items[idx], dict) else {}
				merged = {**prev, **entry}
				merged["id"] = prev.get("id") or entry["id"]
				merged["name"] = prev.get("name") or entry["name"]
				merged["scheme_code"] = prev.get("scheme_code") or entry.get("scheme_code") or ""
				if prev.get("linked_account"):
					merged["linked_account"] = prev["linked_account"]
				if prev.get("institution"):
					merged["institution"] = prev["institution"]
				if prev.get("isin") and not entry.get("isin"):
					merged["isin"] = prev["isin"]
				if prev.get("holder") and not entry.get("holder"):
					merged["holder"] = prev["holder"]
				items[idx] = merged
				stats["updated"] += 1
			else:
				items.append(entry)
				by_name[entry["name"].lower()] = len(items) - 1
				if isin_key:
					by_isin[isin_key] = len(items) - 1
				stats["added"] += 1
		stats["total"] = len(items)
		return items

	_locked_update_default_json(key, _merge, default=[])
	return {"ok": True, "added": stats["added"], "updated": stats["updated"], "total_holdings": stats["total"]}


# ---------- 3. SMTP / Outgoing Email Readiness Check ----------
@frappe.whitelist()
def get_email_digest_status():
	"""Check whether an outgoing Email Account is configured (never exposes passwords/keys; hides email_id from non-System Managers)."""
	_resolve_portal_company()
	is_sm = "System Manager" in set(frappe.get_roles(frappe.session.user))
	accts = frappe.get_all(
		"Email Account",
		filters={"enable_outgoing": 1},
		fields=["name", "email_id", "default_outgoing", "service"],
		limit_page_length=10,
		ignore_permissions=True,
	)
	default_out = next((a for a in accts if a.default_outgoing), None)
	if default_out and not is_sm:
		default_out = {
			"name": default_out.name,
			"default_outgoing": default_out.default_outgoing,
			"service": default_out.service,
		}
	return {
		"ok": True,
		"configured": bool(default_out),
		"default_account": default_out,
		"outgoing_count": len(accts),
		"setup_url": "/app/email-account",
	}


# ---------- 4. GyFTR Voucher Account Mapping & Preview ----------
def _gyftr_key(company):
	return f"family_gyftr_config::{company}"


@frappe.whitelist()
def get_gyftr_config():
	"""Return mapped GyFTR voucher Asset account and discount/cashback Income account."""
	company, can_write = _resolve_portal_company()
	raw = frappe.db.get_default(_gyftr_key(company)) or "{}"
	try:
		cfg = json.loads(raw) if isinstance(raw, str) else {}
	except Exception:
		cfg = {}

	# Smart auto-defaults matching existing Faisal Household accounts
	v_acct = cfg.get("voucher_account") or ""
	d_acct = cfg.get("discount_account") or ""
	if not v_acct:
		v_acct = frappe.db.get_value("Account", {"company": company, "is_group": 0, "name": ["like", "%Gyftr%"]}, "name") or ""
	if not d_acct:
		d_acct = (
			frappe.db.get_value("Account", {"company": company, "is_group": 0, "account_name": "Cashback"}, "name")
			or frappe.db.get_value("Account", {"company": company, "is_group": 0, "name": ["like", "%Cashback%"], "root_type": "Income"}, "name")
			or ""
		)

	asset_accts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "disabled": 0, "root_type": "Asset"},
		fields=["name", "account_name"],
		order_by="account_name asc",
		limit_page_length=200,
	)
	inc_accts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "disabled": 0, "root_type": "Income"},
		fields=["name", "account_name"],
		order_by="account_name asc",
		limit_page_length=200,
	)
	return {
		"ok": True,
		"can_write": can_write,
		"voucher_account": v_acct,
		"discount_account": d_acct,
		"asset_accounts": asset_accts,
		"income_accounts": inc_accts,
	}


@frappe.whitelist(methods=["POST"])
def save_gyftr_config(voucher_account, discount_account):
	"""Save GyFTR voucher Asset account and discount/cashback Income account mapping."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	for a, expected_root, label in (
		(voucher_account, "Asset", "Voucher Account"),
		(discount_account, "Income", "Discount/Cashback Account"),
	):
		if not a:
			continue
		meta = frappe.db.get_value(
			"Account", a, ["company", "is_group", "root_type"], as_dict=True
		)
		if not meta:
			frappe.throw(_("{0} '{1}' does not exist.").format(label, a), frappe.ValidationError)
		if meta.company != company:
			frappe.throw(_("{0} does not belong to your company.").format(label), frappe.PermissionError)
		if meta.is_group:
			frappe.throw(_("{0} '{1}' cannot be a group account.").format(label, a), frappe.ValidationError)
		if meta.root_type != expected_root:
			frappe.throw(_("{0} '{1}' must be an {2} account.").format(label, a, expected_root), frappe.ValidationError)
	payload = {"voucher_account": str(voucher_account or "").strip(), "discount_account": str(discount_account or "").strip()}
	frappe.db.set_default(_gyftr_key(company), json.dumps(payload))
	return {"ok": True, **payload}


@frappe.whitelist()
def preview_gyftr_email_parse(subject="", body=""):
	"""Preview parsing a GyFTR voucher order confirmation email using parse_gyftr_email()."""
	_resolve_portal_company()
	from family_erp.tasks.parsers.gyftr import parse_gyftr_email
	parsed = parse_gyftr_email(subject=subject, body=body, tx_date=str(today()))
	if not parsed:
		return {"ok": False, "message": "Could not detect a positive voucher amount in the pasted email."}
	cfg = get_gyftr_config()
	return {
		"ok": True,
		"parsed": parsed,
		"voucher_account": cfg["voucher_account"],
		"discount_account": cfg["discount_account"],
	}


# ---------- 5. 1-Click Seed Budgets from 6-Mo Median & Clear Noise Email Logs ----------
@frappe.whitelist(methods=["POST"])
def seed_budgets_from_median(top_n=10):
	"""Create monthly Family Budget Limit rows from 6-month category medians (skipping excluded/existing categories)."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	from datetime import date
	from frappe.utils import add_months
	from family_erp.api.planning import _read_predict_exclusions, predict_monthly_expense
	pred = predict_monthly_expense(6)
	cats = [c for c in (pred.get("categories") or []) if not c.get("excluded") and flt(c.get("included_total")) > 0]
	all_months = [m["month"] for m in (pred.get("monthly_series") or []) if m.get("month")]
	excl = _read_predict_exclusions(company)
	excl_vouchers = excl.get("vouchers") or set()

	# Build per-category monthly buckets from completed months to compute true medians
	today_d = getdate(today())
	cur_month_start = date(today_d.year, today_d.month, 1)
	start_dt = add_months(cur_month_start, -6)
	cat_monthly = {}
	if cats:
		acct_names = tuple(c["account"] for c in cats)
		gl_rows = frappe.db.sql(
			"""SELECT gle.account,
			          DATE_FORMAT(gle.posting_date, '%%Y-%%m') AS ym,
			          gle.voucher_no AS voucher,
			          ROUND(gle.debit - gle.credit, 2) AS amount
			   FROM `tabGL Entry` gle
			   WHERE gle.company = %s AND gle.is_cancelled = 0
			     AND gle.voucher_type != 'Period Closing Voucher'
			     AND gle.account IN %s
			     AND gle.posting_date >= %s AND gle.posting_date < %s""",
			(company, acct_names, str(start_dt), str(cur_month_start)),
			as_dict=True,
		)
		for r in gl_rows:
			if r.voucher in excl_vouchers:
				continue
			amt = flt(r.amount)
			if amt == 0:
				continue
			mb = cat_monthly.setdefault(r.account, {})
			mb[r.ym] = mb.get(r.ym, 0.0) + amt

	def _median(vals):
		if not vals:
			return 0.0
		sv = sorted(vals)
		mid = len(sv) // 2
		return sv[mid] if len(sv) % 2 == 1 else (sv[mid - 1] + sv[mid]) / 2.0

	existing = set(
		frappe.get_all(
			"Family Budget Limit",
			filters={"company": company, "is_active": 1, "period_type": "Monthly"},
			pluck="expense_account",
			ignore_permissions=True,
		)
	)
	created = []
	for c in cats:
		if len(created) >= max(1, min(25, int(flt(top_n or 10)))):
			break
		acct = c["account"]
		if acct in existing:
			continue
		mb = cat_monthly.get(acct, {})
		if all_months:
			mo_vals = [max(0.0, mb.get(m, 0.0)) for m in all_months]
		else:
			mo_vals = [max(0.0, v) for v in mb.values()]
		mo_med = _median(mo_vals) if mo_vals else 0.0
		if mo_med <= 0:
			continue
		# Round up to nearest ₹500
		import math
		limit_amt = float(math.ceil(mo_med / 500.0) * 500)
		doc = frappe.get_doc({
			"doctype": "Family Budget Limit",
			"company": company,
			"budget_name": (c.get("account_name") or acct)[:60],
			"expense_account": acct,
			"limit_amount": limit_amt,
			"period_type": "Monthly",
			"alert_pct": 80,
			"is_active": 1,
		})
		doc.flags.ignore_permissions = True
		doc.insert()
		created.append({"name": doc.name, "account": acct, "limit": limit_amt})
	return {"ok": True, "created_count": len(created), "created": created}


@frappe.whitelist(methods=["POST"])
def clear_noise_unmatched_logs():
	"""Delete Unmatched Email Statement Logs sent by Google security/forwarding notifications."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	from email.utils import parseaddr

	noise = {"no-reply@accounts.google.com", "no-reply@google.com", "forwarding-noreply@google.com"}
	logs = frappe.get_all(
		"Email Statement Log",
		filters={"company": company, "status": "Unmatched"},
		fields=["name", "from_address"],
		ignore_permissions=True,
	)
	deleted = 0
	for lg in logs:
		bare = (parseaddr(lg.from_address or "")[1] or "").strip().lower()
		if bare in noise:
			frappe.delete_doc("Email Statement Log", lg.name, ignore_permissions=True, force=True)
			deleted += 1
	return {"ok": True, "deleted": deleted}


# ---------- 6. Property Yield & Per-Property Annual Expense Summary (24a) ----------
@frappe.whitelist()
def get_property_yield_summary(fy=None):
	"""Compute per-property and owner-wise annual Rent, TNEB, Tax/Maintenance, Net Income & Yield %."""
	from family_erp.api.strategic import _parse_fy

	portal_company, _can_write = _resolve_portal_company()
	can_multi = has_cross_company_property_access()
	fy_label, start_dt, end_dt = _parse_fy(fy)

	prop_filters = {}
	if not can_multi and portal_company:
		prop_filters["owner_company"] = portal_company
	properties = frappe.get_list(
		"Property",
		filters=prop_filters,
		fields=["name", "property_name", "owner_company", "property_type", "cost_center"],
		order_by="owner_company asc, property_name asc",
		limit_page_length=200,
	)

	# Gather Rent from Tenant Monthly Bills (FY)
	bill_filters = {"docstatus": 1, "posting_date": ["between", [start_dt, end_dt]]}
	if not can_multi and portal_company:
		bill_filters["owner_company"] = portal_company
	bills = frappe.get_list(
		"Tenant Monthly Bill",
		filters=bill_filters,
		fields=["property", "rent_amount"],
		limit_page_length=5000,
	)
	rent_by_prop = {}
	for b in bills:
		rent_by_prop[b.property] = rent_by_prop.get(b.property, 0.0) + flt(b.rent_amount)

	# Fallback annual rent from active Income recurring rules matching property name
	rec_inc = frappe.get_all(
		"Family Recurring Rule",
		filters={"is_active": 1, "tx_type": "Income"},
		fields=["company", "rule_name", "amount", "frequency", "repeat_interval"],
		ignore_permissions=True,
	)

	# Gather TNEB totals in FY per property
	tneb_filters = {"due_date": ["between", [start_dt, end_dt]]}
	if not can_multi and portal_company:
		tneb_filters["owner_company"] = portal_company
	tneb_rows = frappe.get_list(
		"TNEB Meter Reading",
		filters=tneb_filters,
		fields=["property", "amount_to_be_paid", "units_consumed"],
		limit_page_length=5000,
	)
	tneb_by_prop = {}
	for tr in tneb_rows:
		if not tr.property:
			continue
		t = tneb_by_prop.setdefault(tr.property, {"amt": 0.0, "units": 0.0})
		t["amt"] += flt(tr.amount_to_be_paid)
		t["units"] += flt(tr.units_consumed)

	# Gather Real Estate manual holdings (to compute Yield % without double-counting across multiple properties)
	est_val_by_prop = {}
	matched_holding_ids = set()
	checked_companies = {p.owner_company for p in properties if p.owner_company} | ({portal_company} if portal_company else set())
	props_sorted = sorted(properties, key=lambda p: -len(str(p.property_name or p.name or "")))
	for comp in checked_companies:
		try:
			items = json.loads(frappe.db.get_default(f"family_holdings::{comp}") or "[]")
		except Exception:
			items = []
		for h in items:
			if (h.get("asset_class") or "").lower() == "real estate" and flt(h.get("current_value")) > 0:
				hid = h.get("id") or f"{comp}::{h.get('name')}"
				if hid in matched_holding_ids:
					continue
				hname = str(h.get("name") or "").lower()
				for p in props_sorted:
					pn = str(p.property_name or p.name or "").lower()
					if pn and pn in hname:
						est_val_by_prop[p.name] = est_val_by_prop.get(p.name, 0.0) + flt(h.get("current_value"))
						matched_holding_ids.add(hid)
						break

	# Gather FY GL Expenses tagged with Property Cost Center (Property Tax, Water Tax, Maintenance)
	cc_list = [p.cost_center for p in properties if p.cost_center]
	exp_by_cc = {}
	if cc_list:
		gl_exp = frappe.db.sql(
			"""SELECT gle.cost_center, ROUND(COALESCE(SUM(gle.debit - gle.credit), 0), 2) AS amt
			   FROM `tabGL Entry` gle
			   INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.is_cancelled = 0 AND gle.voucher_type != 'Period Closing Voucher'
			     AND acc.root_type = 'Expense'
			     AND gle.posting_date BETWEEN %s AND %s
			     AND gle.cost_center IN %s
			   GROUP BY gle.cost_center""",
			(start_dt, end_dt, tuple(cc_list)),
			as_dict=True,
		)
		for g in gl_exp:
			exp_by_cc[g.cost_center] = flt(g.amt)

	prop_rows = []
	owner_map = {}
	for p in properties:
		pn_low = str(p.property_name or p.name).lower()
		ann_rent = flt(rent_by_prop.get(p.name, 0.0))
		rent_source = "Bills" if ann_rent > 0 else "Recurring"
		if ann_rent <= 0:
			for rr in rec_inc:
				if rr.company != p.owner_company:
					continue
				rn_low = str(rr.rule_name or "").lower()
				if "rent" in rn_low and pn_low and (pn_low in rn_low or any(len(tok) >= 5 and tok not in ("house", "phase", "floor", "ground", "first", "second") and tok in rn_low for tok in pn_low.split())):
					freq_low = (rr.frequency or "Monthly").lower()
					iv = max(1, frappe.utils.cint(getattr(rr, "repeat_interval", 1) or 1))
					if freq_low == "daily":
						mult = 365.0 / iv
					elif freq_low == "weekly":
						mult = 52.0 / iv
					elif freq_low == "monthly":
						mult = 12.0 / iv
					else:
						mult = 1.0 / iv
					ann_rent += flt(rr.amount) * mult
		tneb_info = tneb_by_prop.get(p.name, {"amt": 0.0, "units": 0.0})
		tax_maint = flt(exp_by_cc.get(p.cost_center, 0.0)) if p.cost_center else 0.0
		net_inc = round(ann_rent - tax_maint, 2)
		est_val = round(est_val_by_prop.get(p.name, 0.0), 2)
		yield_pct = round((net_inc / est_val) * 100.0, 2) if est_val > 0 else None

		row = {
			"property": p.property_name or p.name,
			"owner_company": p.owner_company,
			"property_type": p.property_type or "",
			"annual_rent": round(ann_rent, 2),
			"rent_source": rent_source if ann_rent > 0 else "-",
			"tax_and_maint": round(tax_maint, 2),
			"tneb_amount": round(tneb_info["amt"], 2),
			"tneb_units": round(tneb_info["units"], 1),
			"net_income": net_inc,
			"est_value": est_val,
			"yield_pct": yield_pct,
		}
		prop_rows.append(row)

		ow = owner_map.setdefault(p.owner_company or "Unassigned", {
			"owner_company": p.owner_company or "Unassigned",
			"property_count": 0,
			"annual_rent": 0.0,
			"tax_and_maint": 0.0,
			"tneb_amount": 0.0,
			"net_income": 0.0,
		})
		ow["property_count"] += 1
		ow["annual_rent"] = round(ow["annual_rent"] + row["annual_rent"], 2)
		ow["tax_and_maint"] = round(ow["tax_and_maint"] + row["tax_and_maint"], 2)
		ow["tneb_amount"] = round(ow["tneb_amount"] + row["tneb_amount"], 2)
		ow["net_income"] = round(ow["net_income"] + row["net_income"], 2)

	prop_rows.sort(key=lambda x: (-x["annual_rent"], -x["tneb_amount"], x["property"]))
	return {
		"ok": True,
		"fy": fy_label,
		"properties": prop_rows,
		"owners": sorted(owner_map.values(), key=lambda x: -x["annual_rent"]),
		"totals": {
			"annual_rent": round(sum(r["annual_rent"] for r in prop_rows), 2),
			"tax_and_maint": round(sum(r["tax_and_maint"] for r in prop_rows), 2),
			"tneb_amount": round(sum(r["tneb_amount"] for r in prop_rows), 2),
			"net_income": round(sum(r["net_income"] for r in prop_rows), 2),
		},
	}
