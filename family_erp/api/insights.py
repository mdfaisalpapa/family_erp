# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import calendar
import datetime
import json

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, flt, get_first_day, get_last_day, getdate, today

from family_erp.api.portal_common import resolve_portal_company as _resolve_portal_company


@frappe.whitelist()
def get_upcoming_due(days_ahead=30, company=None):
	"""Unified Upcoming Due list combining Recurring Rules, unpaid TNEB bills, and active Lease rent dues."""
	from family_erp.setup.permissions import has_cross_company_property_access

	resolved_company, _can_write = _resolve_portal_company()
	if company and company != resolved_company:
		if frappe.session.user == "Administrator" or "System Manager" in frappe.get_roles():
			resolved_company = company
		else:
			frappe.throw(frappe._("You do not have permission to view another company."), frappe.PermissionError)
	company = resolved_company
	horizon = max(7, min(cint(days_ahead or 30), 90))
	start_dt = getdate(today())
	end_dt = getdate(add_days(start_dt, horizon))
	items = []

	try:
		fo_set = set(json.loads(frappe.db.get_default(f"family_forecast_only_rules::{company}") or "[]"))
	except Exception:
		fo_set = set()

	# 1. Active Family Recurring Rules (excluding Forecast-Only rules)
	for r in frappe.get_all(
		"Family Recurring Rule",
		filters={"company": company, "is_active": 1, "next_run_date": ["between", [add_days(start_dt, -7), end_dt]]},
		fields=["name", "rule_name", "next_run_date", "amount", "tx_type", "frequency"],
		order_by="next_run_date asc",
		limit_page_length=50,
	):
		if r.name in fo_set:
			continue
		items.append(
			{
				"kind": "Recurring",
				"title": r.rule_name,
				"subtitle": f"{r.tx_type} · {r.frequency}",
				"due_date": str(r.next_run_date),
				"amount": round(flt(r.amount or 0), 2),
				"overdue": getdate(r.next_run_date) < start_dt,
				"ref": r.name,
				"tab": "automation",
			}
		)

	# 2. Unpaid TNEB Meter Readings (scoped via Frappe User Permissions!)
	tneb_filters = {
		"payment_status": "Unpaid",
		"amount_to_be_paid": [">", 0],
		"due_date": ["<=", str(end_dt)],
		"owner_company": company,
	}
	tneb_rows = frappe.get_list(
		"TNEB Meter Reading",
		filters=tneb_filters,
		fields=["name", "property", "meter_label", "service_no", "owner_company", "due_date", "amount_to_be_paid", "receipt_no"],
		order_by="due_date asc",
		limit_page_length=50,
	)
	# Exclude historical DCRC/IRDC slip placeholder rows when a newer bill on the same service is already Paid
	slip_svcs = {
		t.service_no
		for t in tneb_rows
		if t.service_no and str(t.receipt_no or "").upper().startswith("TO_") and str(t.receipt_no or "").upper().endswith("_SLIP")
	}
	latest_paid_by_svc = {}
	if slip_svcs:
		for p in frappe.get_all(
			"TNEB Meter Reading",
			filters={"service_no": ["in", list(slip_svcs)], "payment_status": "Paid"},
			fields=["service_no", "due_date"],
			ignore_permissions=True,
		):
			if p.due_date:
				cur = latest_paid_by_svc.get(p.service_no)
				if not cur or getdate(p.due_date) > getdate(cur):
					latest_paid_by_svc[p.service_no] = getdate(p.due_date)
	for t in tneb_rows:
		if not t.due_date:
			continue
		rcpt_up = str(t.receipt_no or "").upper()
		if (
			rcpt_up.startswith("TO_")
			and rcpt_up.endswith("_SLIP")
			and latest_paid_by_svc.get(t.service_no)
			and getdate(t.due_date) < latest_paid_by_svc[t.service_no]
		):
			continue
		items.append(
			{
				"kind": "TNEB",
				"title": f"{t.property or t.service_no}" + (f" · {t.meter_label}" if t.meter_label else ""),
				"subtitle": f"{t.service_no} · {t.owner_company or ''}",
				"due_date": str(t.due_date),
				"amount": round(flt(t.amount_to_be_paid or 0), 2),
				"overdue": getdate(t.due_date) < start_dt,
				"ref": t.name,
				"tab": "tneb",
			}
		)

	# 2b. Credit Card Dues (strictly from statement Total Amount Due minus payments after statement date; unbilled spend excluded)
	try:
		from family_erp.api.planning import get_credit_card_cycles

		cc_data = get_credit_card_cycles(company=company) or {}
		try:
			cc_cfg = json.loads(frappe.db.get_default(f"family_cc_settings::{company}") or "{}")
		except Exception:
			cc_cfg = {}
		try:
			cc_stmt_meta = json.loads(frappe.db.get_default(f"family_cc_stmt_meta::{company}") or "{}")
		except Exception:
			cc_stmt_meta = {}
		for card in cc_data.get("cards") or []:
			stmt_due_rem = card.get("statement_due_remaining")
			if stmt_due_rem is None:
				continue
			due_amt = round(flt(stmt_due_rem), 2)
			if due_amt < 1.0:
				continue
			acct = card.get("account") or ""
			cfg = cc_cfg.get(acct) or {}
			smeta = cc_stmt_meta.get(acct) or {}
			stmt_due_str = (smeta.get("due_date") or "").strip()
			stmt_dt_str = (smeta.get("statement_date") or "").strip()
			due_day = cint(cfg.get("due_day") or 0)
			last_stmt = stmt_dt_str or card.get("last_stmt_date")
			due_dt = None
			due_source = ""
			if stmt_due_str:
				try:
					due_dt = getdate(stmt_due_str)
					due_source = "From statement"
				except Exception:
					due_dt = None
			if due_dt is None and 1 <= due_day <= 31:
				def _clamp_day(y, m, d):
					return datetime.date(y, m, min(d, calendar.monthrange(y, m)[1]))
				cand = _clamp_day(start_dt.year, start_dt.month, due_day)
				if cand < start_dt:
					nxt = add_months(start_dt.replace(day=1), 1)
					cand = _clamp_day(nxt.year, nxt.month, due_day)
				due_dt = cand
				due_source = "From card settings"
			elif due_dt is None and last_stmt:
				try:
					due_dt = getdate(add_days(getdate(last_stmt), 20))
					due_source = "Est. due date"
				except Exception:
					due_dt = start_dt
					due_source = "Est. due date"
			elif due_dt is None:
				due_dt = start_dt
				due_source = "Est. due date"
			if due_dt > end_dt and due_dt >= start_dt:
				continue
			sub_parts = []
			if last_stmt:
				sub_parts.append(f"Stmt {last_stmt}")
			paid_since = round(flt(card.get("payments_since") or 0), 2)
			if paid_since >= 1.0:
				sub_parts.append(f"Paid ₹{paid_since:,.2f} after stmt")
			if due_source:
				sub_parts.append(due_source)
			items.append(
				{
					"kind": "Credit Card",
					"title": card.get("account_name") or acct,
					"subtitle": " · ".join(sub_parts) or "Statement due",
					"due_date": str(due_dt),
					"amount": due_amt,
					"overdue": due_dt < start_dt,
					"ref": acct,
					"tab": "accounts",
					"subtab": "accounts-cards",
				}
			)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Upcoming Dues Credit Card load error")

	# 3. Active Lease Agreements not yet billed for the current month + Expiring within 60 days
	cur_month = str(start_dt)[:7]
	lease_filters = {"status": "Active", "owner_company": company}
	active_leases = frappe.get_list(
		"Lease Agreement",
		filters=lease_filters,
		fields=["name", "property", "portion_label", "tenant", "owner_company", "monthly_rent", "end_date"],
		limit_page_length=100,
	)
	if active_leases:
		billed_leases = set(
			frappe.get_all(
				"Tenant Monthly Bill",
				filters={"billing_month": cur_month, "docstatus": ["!=", 2], "lease_agreement": ["in", [l.name for l in active_leases]]},
				pluck="lease_agreement",
				ignore_permissions=True,
			)
		)
		month_due = str(get_first_day(start_dt))
		expiry_horizon = getdate(add_days(start_dt, 60))
		for l in active_leases:
			lbl = l.property + (f" ({l.portion_label})" if l.portion_label else "")
			if l.name not in billed_leases:
				items.append(
					{
						"kind": "Rent Due",
						"title": lbl,
						"subtitle": f"Unbilled {cur_month} · {l.tenant}",
						"due_date": month_due,
						"amount": round(flt(l.monthly_rent or 0), 2),
						"overdue": False,
						"ref": l.name,
						"tab": "properties",
					}
				)
			if l.end_date and getdate(l.end_date) <= expiry_horizon:
				items.append(
					{
						"kind": "Lease Expiry",
						"title": lbl,
						"subtitle": f"Ends {l.end_date} · {l.tenant}",
						"due_date": str(l.end_date),
						"amount": 0.0,
						"overdue": getdate(l.end_date) < start_dt,
						"ref": l.name,
						"tab": "properties",
					}
				)

	items.sort(key=lambda x: (0 if x["overdue"] else 1, x["due_date"], x["kind"]))
	return {
		"ok": True,
		"items": items[:50],
		"summary": {
			"total": len(items),
			"overdue": sum(1 for i in items if i["overdue"]),
			"tneb_total": round(sum(i["amount"] for i in items if i["kind"] == "TNEB"), 2),
			"cc_total": round(sum(i["amount"] for i in items if i["kind"] == "Credit Card"), 2),
			"recurring_total": round(sum(i["amount"] for i in items if i["kind"] == "Recurring"), 2),
			"rent_total": round(sum(i["amount"] for i in items if i["kind"] == "Rent Due"), 2),
		},
	}


@frappe.whitelist()
def get_net_worth_and_savings_trend(months=12, company=None):
	"""Return monthly Assets, Liabilities, Net Worth, Income, Expense, and Savings Rate % from GL Entry."""
	resolved_company, _can_write = _resolve_portal_company()
	if company and company != resolved_company:
		if frappe.session.user == "Administrator" or "System Manager" in frappe.get_roles():
			resolved_company = company
		else:
			frappe.throw(frappe._("You do not have permission to view another company."), frappe.PermissionError)
	company = resolved_company
	n = max(3, min(cint(months or 12), 24))
	end_ref = getdate(today())
	first_month = get_first_day(add_months(end_ref, -(n - 1)))

	# Opening Asset / Liability balance before the chart window
	opening_rows = frappe.db.sql(
		"""SELECT a.root_type, COALESCE(SUM(gle.debit - gle.credit), 0) AS net
		   FROM `tabGL Entry` gle
		   INNER JOIN `tabAccount` a ON a.name = gle.account
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND gle.posting_date < %s
		     AND a.root_type IN ('Asset', 'Liability')
		   GROUP BY a.root_type""",
		(company, first_month),
		as_dict=True,
	)
	cum_assets = 0.0
	cum_liab = 0.0
	for r in opening_rows:
		if r.root_type == "Asset":
			cum_assets = flt(r.net or 0)
		elif r.root_type == "Liability":
			cum_liab = -flt(r.net or 0)

	monthly_rows = frappe.db.sql(
		"""SELECT DATE_FORMAT(gle.posting_date, '%%Y-%%m') AS ym,
		          a.root_type,
		          COALESCE(SUM(gle.debit - gle.credit), 0) AS net_dr
		   FROM `tabGL Entry` gle
		   INNER JOIN `tabAccount` a ON a.name = gle.account
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND (gle.voucher_type != 'Period Closing Voucher' OR a.root_type IN ('Asset', 'Liability'))
		     AND gle.posting_date >= %s AND gle.posting_date <= %s
		     AND a.root_type IN ('Asset', 'Liability', 'Income', 'Expense')
		   GROUP BY ym, a.root_type""",
		(company, first_month, end_ref),
		as_dict=True,
	)
	bucket = {}
	for r in monthly_rows:
		bucket.setdefault(r.ym, {})[r.root_type] = flt(r.net_dr or 0)

	series = []
	for i in range(n):
		dt = add_months(first_month, i)
		ym = str(dt)[:7]
		b = bucket.get(ym, {})
		cum_assets += flt(b.get("Asset", 0.0))
		cum_liab += -flt(b.get("Liability", 0.0))
		inc = round(-flt(b.get("Income", 0.0)), 2)
		exp = round(flt(b.get("Expense", 0.0)), 2)
		savings = round(inc - exp, 2)
		rate = round((savings / inc) * 100.0, 1) if inc > 0 else 0.0
		series.append(
			{
				"month": ym,
				"label": f"{calendar.month_abbr[getdate(dt).month]} '{str(getdate(dt).year)[-2:]}",
				"assets": round(cum_assets, 2),
				"liabilities": round(cum_liab, 2),
				"net_worth": round(cum_assets - cum_liab, 2),
				"income": inc,
				"expense": exp,
				"savings": savings,
				"savings_rate": rate,
			}
		)

	return {"ok": True, "company": company, "series": series}


@frappe.whitelist()
def suggest_budget_limits(months=3):
	"""Suggest monthly Family Budget Limit amounts from trailing N-month average expenses."""
	company, can_write = _resolve_portal_company()
	n = max(1, min(cint(months or 3), 12))
	end_ref = get_last_day(add_months(getdate(today()), -1))
	start_ref = get_first_day(add_months(end_ref, -(n - 1)))

	existing = set(
		frappe.get_all("Family Budget Limit", filters={"company": company, "is_active": 1}, pluck="expense_account")
	)
	rows = frappe.db.sql(
		"""SELECT gle.account, a.account_name,
		          COALESCE(SUM(gle.debit - gle.credit), 0) AS total_spent
		   FROM `tabGL Entry` gle
		   INNER JOIN `tabAccount` a ON a.name = gle.account
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND gle.voucher_type != 'Period Closing Voucher'
		     AND a.root_type = 'Expense' AND a.is_group = 0
		     AND gle.posting_date BETWEEN %s AND %s
		   GROUP BY gle.account, a.account_name
		   HAVING total_spent > 100
		   ORDER BY total_spent DESC
		   LIMIT 25""",
		(company, start_ref, end_ref),
		as_dict=True,
	)
	suggestions = []
	for r in rows:
		avg_amt = flt(r.total_spent) / n
		# Round up to nearest 100
		rounded = float(int((avg_amt + 99) // 100) * 100)
		suggestions.append(
			{
				"account": r.account,
				"account_name": r.account_name or r.account,
				"avg_monthly": round(avg_amt, 2),
				"suggested_limit": rounded,
				"has_budget": r.account in existing,
			}
		)
	return {"ok": True, "can_write": can_write, "months": n, "suggestions": suggestions}


@frappe.whitelist()
def get_command_palette_index():
	"""Lightweight lookup index for Ctrl+K / Cmd+K quick navigation."""
	from family_erp.setup.tenant_permissions import get_property_accessible_companies, get_user_allowed_family_groups

	company, can_write = _resolve_portal_company()
	accounts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0},
		fields=["name", "account_name", "root_type", "account_type"],
		order_by="account_name asc",
		limit_page_length=250,
	)
	allowed_prop_cos = get_property_accessible_companies()
	prop_filters = {} if allowed_prop_cos is None else ({"owner_company": ["in", allowed_prop_cos]} if allowed_prop_cos else {"owner_company": company})
	properties = frappe.get_list(
		"Property",
		filters=prop_filters,
		fields=["name", "property_name", "owner_company"],
		order_by="property_name asc",
		limit_page_length=50,
	)
	allowed_groups = get_user_allowed_family_groups()
	rule_filters = {"is_active": 1}
	if allowed_groups is not None:
		rule_filters["family_group"] = ["in", allowed_groups] if allowed_groups else "__none__"
	rules = frappe.get_all(
		"Family Automation Rule",
		filters=rule_filters,
		fields=["name", "title"],
		order_by="title asc",
		limit_page_length=150,
	)
	return {"ok": True, "can_write": can_write, "accounts": accounts, "properties": properties, "rules": rules}
