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

from family_erp.api.portal_common import resolve_portal_company as _resolve_portal_company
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
			"""SELECT COALESCE(SUM(gle.debit - gle.credit), 0)
			   FROM `tabGL Entry` gle INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company = %s AND gle.is_cancelled = 0
			     AND acc.account_type IN ('Bank', 'Cash') AND acc.is_group = 0""",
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

	# Include manual holdings
	try:
		holdings = json.loads(frappe.db.get_default(f"family_holdings::{company}") or "[]")
		holdings_val = sum(flt(h.get("current_value")) for h in holdings if isinstance(h, dict))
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

	# Rent Collection Efficiency (scoped by role)
	bill_where = ["tmb.docstatus = 1"]
	bill_params = []
	if not has_cross_company_property_access():
		bill_where.append("tmb.owner_company = %s")
		bill_params.append(company)
	rent_agg = frappe.db.sql(
		f"""SELECT COALESCE(SUM(tmb.total_amount), 0) AS billed,
		           COALESCE(SUM(COALESCE(si.outstanding_amount, 0)), 0) AS unpaid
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
	lease_filters = {"status": "Active"}
	if not has_cross_company_property_access():
		lease_filters["owner_company"] = company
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

	reader = csv.DictReader(io.StringIO(raw))
	if not reader.fieldnames:
		frappe.throw(_("Could not detect CSV headers."))

	def _pick(row, candidates):
		norm = {str(k or "").strip().lower(): v for k, v in row.items()}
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
	try:
		items = json.loads(frappe.db.get_default(key) or "[]")
		if not isinstance(items, list):
			items = []
	except Exception:
		items = []
	by_name = {str(x.get("name") or "").strip().lower(): i for i, x in enumerate(items)}

	added = 0
	updated = 0
	for row in reader:
		name = _pick(row, ["instrument", "symbol", "scheme name", "scheme", "fund name", "security", "name"])
		if not name:
			continue
		qty = _num(_pick(row, ["qty", "quantity", "units", "balance units"]))
		avg_cost = _num(_pick(row, ["avg. cost", "avg cost", "average cost", "cost price", "buy avg"]))
		cost_total = _num(_pick(row, ["invested", "cost basis", "cost value", "purchase value"]))
		cur_val = _num(_pick(row, ["cur. val", "current value", "market value", "valuation", "value"]))
		ltp = _num(_pick(row, ["ltp", "nav", "last price", "price"]))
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

		entry = {
			"id": uuid.uuid4().hex[:10],
			"name": name[:80],
			"asset_class": cls,
			"institution": "CSV Import",
			"cost_basis": round(cost_total, 2),
			"current_value": round(cur_val, 2),
			"units": round(qty, 4) if qty > 0 else 0,
			"updated_on": str(today()),
			"notes": "Imported from CSV",
		}
		lk = name.lower()
		if lk in by_name:
			idx = by_name[lk]
			entry["id"] = items[idx].get("id") or entry["id"]
			entry["scheme_code"] = items[idx].get("scheme_code") or ""
			items[idx] = entry
			updated += 1
		else:
			items.append(entry)
			by_name[lk] = len(items) - 1
			added += 1

	frappe.db.set_default(key, json.dumps(items))
	frappe.db.commit()
	return {"ok": True, "added": added, "updated": updated, "total_holdings": len(items)}


# ---------- 3. SMTP / Outgoing Email Readiness Check ----------
@frappe.whitelist()
def get_email_digest_status():
	"""Check whether an outgoing Email Account is configured (never exposes passwords/keys)."""
	accts = frappe.get_all(
		"Email Account",
		filters={"enable_outgoing": 1},
		fields=["name", "email_id", "default_outgoing", "service"],
		limit_page_length=10,
		ignore_permissions=True,
	)
	default_out = next((a for a in accts if a.default_outgoing), None)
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
	for a in (voucher_account, discount_account):
		if a and frappe.db.get_value("Account", a, "company") != company:
			frappe.throw(_("Account does not belong to your company."), frappe.PermissionError)
	payload = {"voucher_account": str(voucher_account or "").strip(), "discount_account": str(discount_account or "").strip()}
	frappe.db.set_default(_gyftr_key(company), json.dumps(payload))
	frappe.db.commit()
	return {"ok": True, **payload}


@frappe.whitelist()
def preview_gyftr_email_parse(subject="", body=""):
	"""Preview parsing a GyFTR voucher order confirmation email using parse_gyftr_email()."""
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
	from family_erp.api.planning import predict_monthly_expense
	pred = predict_monthly_expense(6)
	cats = [c for c in (pred.get("categories") or []) if not c.get("excluded") and flt(c.get("included_total")) > 0]
	months = max(1, int(pred.get("months_analyzed") or 1))
	existing = set(
		frappe.get_all(
			"Family Budget Limit",
			filters={"company": company, "is_active": 1},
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
		mo_avg = flt(c["included_total"]) / months
		# Round up to nearest ₹500 (minimum ₹500)
		limit_amt = max(500.0, round((mo_avg + 249.0) / 500.0) * 500.0)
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
	frappe.db.commit()
	return {"ok": True, "created_count": len(created), "created": created}


@frappe.whitelist(methods=["POST"])
def clear_noise_unmatched_logs():
	"""Delete Unmatched Email Statement Logs sent by Google security/forwarding notifications."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	noise = ["no-reply@accounts.google.com", "no-reply@google.com", "forwarding-noreply@google.com"]
	logs = frappe.get_all(
		"Email Statement Log",
		filters={"company": company, "status": "Unmatched"},
		fields=["name", "from_address"],
		ignore_permissions=True,
	)
	deleted = 0
	for lg in logs:
		fa = (lg.from_address or "").lower()
		if any(n in fa for n in noise):
			frappe.delete_doc("Email Statement Log", lg.name, ignore_permissions=True, force=True)
			deleted += 1
	frappe.db.commit()
	return {"ok": True, "deleted": deleted}
