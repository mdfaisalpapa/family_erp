# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Household & Property Operations APIs:
- Property Compliance & Renewal Tracker
- TNEB Paid / Unpaid Status + Auto-Match against Journal Entries
- Tenant Statement & Move-Out Deposit Settlement Calculator
- Document Vault & Nominee Emergency Binder
- 1-Click Rule Learning from Inline Corrections
- Income Stream Stability & Vacancy Stress Test + FIRE Projection
- Data Integrity Health Check & Backup Timestamp
- Global Deep Search (Transactions, TNEB Service Nos, Tenants)
"""

import json
import os
import re
import uuid
from datetime import date

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, flt, getdate, today

from family_erp.api.portal_common import (
	LIQUID_ACCOUNT_NOT_CLEARING_SQL,
	escape_like as _escape_like,
	locked_update_default_json as _locked_update_default_json,
	resolve_portal_company as _resolve_portal_company,
)
from family_erp.api.strategic import _parse_fy
from family_erp.setup.permissions import has_cross_company_property_access


def _read_dv_json(key, default):
	raw = frappe.db.get_default(key)
	if not raw:
		return default
	try:
		val = json.loads(raw)
		return val if isinstance(val, type(default)) else default
	except Exception:
		return default


def _write_dv_json(key, val):
	frappe.db.set_default(key, json.dumps(val))


# ---------- 1. Property Compliance & Renewal Tracker ----------
def _comp_key(company):
	return f"family_compliance_items::{company}"


@frappe.whitelist()
def get_compliance_items():
	"""Return property/household compliance & renewal items with days-until-due status."""
	company, can_write = _resolve_portal_company()
	items = _read_dv_json(_comp_key(company), [])
	now_d = getdate(today())
	enriched = []
	for it in items:
		due_s = it.get("due_date") or ""
		days_left = None
		urgency = "ok"
		if due_s:
			try:
				days_left = (getdate(due_s) - now_d).days
				if days_left < 0:
					urgency = "overdue"
				elif days_left <= 30:
					urgency = "due_soon"
			except Exception as exc:
				frappe.logger("family_erp").warning(f"Invalid due date in household_ops: {exc}")
		enriched.append({**it, "days_left": days_left, "urgency": urgency})
	enriched.sort(key=lambda x: (x["days_left"] is None, x["days_left"] if x["days_left"] is not None else 9999))
	return {
		"ok": True,
		"can_write": can_write,
		"items": enriched,
		"overdue_count": sum(1 for x in enriched if x["urgency"] == "overdue"),
		"due_soon_count": sum(1 for x in enriched if x["urgency"] == "due_soon"),
	}


@frappe.whitelist(methods=["POST"])
def save_compliance_item(item_json):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	data = json.loads(item_json) if isinstance(item_json, str) else (item_json or {})
	title = str(data.get("title") or "").strip()
	if not title:
		frappe.throw(_("Title is required."))
	cid = str(data.get("id") or "").strip() or uuid.uuid4().hex[:10]
	entry = {
		"id": cid,
		"title": title[:80],
		"category": str(data.get("category") or "Property Tax")[:40],
		"property": str(data.get("property") or "")[:80],
		"due_date": str(data.get("due_date") or today())[:10],
		"amount": round(max(0.0, flt(data.get("amount"))), 2),
		"frequency": str(data.get("frequency") or "Half-Yearly")[:24],
		"notes": str(data.get("notes") or "")[:200],
	}
	def _updater(cur):
		items = cur if isinstance(cur, list) else []
		for i, ex in enumerate(items):
			if ex.get("id") == cid:
				items[i] = entry
				return items
		items.append(entry)
		return items

	_locked_update_default_json(_comp_key(company), _updater, default=[])
	return {"ok": True, "item": entry}


@frappe.whitelist(methods=["POST"])
def delete_compliance_item(item_id):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	target_id = str(item_id or "").strip()
	_locked_update_default_json(
		_comp_key(company),
		lambda cur: [x for x in (cur if isinstance(cur, list) else []) if x.get("id") != target_id],
		default=[],
	)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def advance_compliance_item(item_id):
	"""Mark a compliance item paid for the current cycle and roll due_date forward."""
	from frappe.utils import add_months
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	target_id = str(item_id or "").strip()
	holder = {}

	def _updater(cur):
		items = cur if isinstance(cur, list) else []
		for it in items:
			if it.get("id") == target_id:
				freq = (it.get("frequency") or "Yearly").lower()
				months = 6 if "half" in freq else (3 if "quarter" in freq else (1 if "month" in freq else 12))
				cur_dt = getdate(it.get("due_date") or today())
				it["last_paid_date"] = str(today())
				it["due_date"] = str(add_months(cur_dt, months))
				holder["item"] = it
				return items
		frappe.throw(_("Compliance item not found."), frappe.DoesNotExistError)

	_locked_update_default_json(_comp_key(company), _updater, default=[])
	return {"ok": True, "item": holder["item"]}


# ---------- 2. TNEB Paid / Unpaid Tracker + Auto-Match ----------
def _tneb_paid_key(company):
	return f"family_tneb_paid_map::{company}"


@frappe.whitelist()
def get_tneb_paid_status():
	company, can_write = _resolve_portal_company()
	paid_map = _read_dv_json(_tneb_paid_key(company), {})
	return {"ok": True, "can_write": can_write, "paid_map": paid_map}


@frappe.whitelist(methods=["POST"])
def toggle_tneb_paid(reading_name, paid=1, voucher_no=""):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	paid_map = _read_dv_json(_tneb_paid_key(company), {})
	key = str(reading_name or "").strip()

	def _updater(cur):
		pm = cur if isinstance(cur, dict) else {}
		if cint(paid):
			pm[key] = {"paid_on": str(today()), "voucher": str(voucher_no or "").strip()}
		else:
			pm.pop(key, None)
		return pm

	_locked_update_default_json(_tneb_paid_key(company), _updater, default={})
	return {"ok": True, "reading_name": key, "paid": bool(cint(paid))}


@frappe.whitelist(methods=["POST"])
def auto_match_tneb_payments():
	"""Match unpaid TNEB Meter Readings against submitted Journal Entries (requires service/consumer match)."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	paid_map = _read_dv_json(_tneb_paid_key(company), {})
	filters = {"amount_to_be_paid": [">", 0], "owner_company": company}
	readings = frappe.get_list(
		"TNEB Meter Reading",
		filters=filters,
		fields=["name", "service_no", "consumer_name", "due_date", "assessment_date", "amount_to_be_paid", "payment_status"],
		order_by="due_date desc",
		limit_page_length=300,
	)

	jes = frappe.db.sql(
		"""SELECT je.name, je.posting_date, COALESCE(je.user_remark, '') AS remark,
		          ROUND(SUM(jea.debit_in_account_currency), 2) AS amount
		   FROM `tabJournal Entry` je
		   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
		   WHERE je.company = %s AND je.docstatus = 1
		     AND (LOWER(COALESCE(je.user_remark, '')) LIKE '%%tneb%%'
		       OR LOWER(COALESCE(je.user_remark, '')) LIKE '%%tangedco%%'
		       OR LOWER(COALESCE(je.user_remark, '')) LIKE '%%eb bill%%'
		       OR LOWER(jea.account) LIKE '%%electricity%%'
		       OR LOWER(jea.account) LIKE '%%tneb%%')
		   GROUP BY je.name, je.posting_date, je.user_remark
		   ORDER BY je.posting_date DESC
		   LIMIT 500""",
		(company,),
		as_dict=True,
	)

	used_jvs = {
		v.get("voucher")
		for v in paid_map.values()
		if isinstance(v, dict) and v.get("voucher")
	}
	new_matches = {}
	for r in readings:
		if r.name in paid_map or r.payment_status == "Paid":
			continue
		amt = flt(r.amount_to_be_paid)
		svc = str(r.service_no or "").strip()
		consumer = str(r.consumer_name or "").strip().lower()
		ref_dt = getdate(r.assessment_date or r.due_date) if (r.assessment_date or r.due_date) else None
		for j in jes:
			if j.name in used_jvs:
				continue
			if abs(flt(j.amount) - amt) > 1.0:
				continue
			remark_str = j.remark or ""
			remark_low = remark_str.lower()
			svc_match = bool(svc and svc in remark_str)
			consumer_match = bool(consumer and len(consumer) >= 4 and consumer in remark_low)
			if not (svc_match or consumer_match):
				continue
			if ref_dt:
				diff_d = (getdate(j.posting_date) - ref_dt).days
				max_days = 90 if svc_match else 45
				if not (-5 <= diff_d <= max_days):
					continue
			new_matches[r.name] = {
				"paid_on": str(j.posting_date),
				"voucher": j.name,
				"amount": round(amt, 2),
			}
			used_jvs.add(j.name)
			break

	matched = len(new_matches)
	total_paid = len(paid_map)
	if new_matches:
		def _merge_paid(cur):
			nonlocal total_paid
			pm = cur if isinstance(cur, dict) else {}
			for rname, info in new_matches.items():
				pm[rname] = {"paid_on": info["paid_on"], "voucher": info["voucher"]}
			total_paid = len(pm)
			return pm

		_locked_update_default_json(_tneb_paid_key(company), _merge_paid, default={})
		for rname, info in new_matches.items():
			frappe.db.set_value(
				"TNEB Meter Reading",
				rname,
				{
					"payment_status": "Paid",
					"payment_date": info["paid_on"],
					"amount_paid": info["amount"],
				},
			)
	return {"ok": True, "matched": matched, "total_paid_tracked": total_paid}


# ---------- 3. Tenant Statement & Move-Out Deposit Settlement ----------
@frappe.whitelist()
def get_tenant_statement(lease_name):
	"""Return full ledger statement for a tenant Lease Agreement (deposit, bills, payments, balance)."""
	portal_company, _can_write = _resolve_portal_company()
	lease = frappe.db.get_value(
		"Lease Agreement",
		lease_name,
		["name", "property", "portion_label", "owner_company", "tenant", "start_date", "end_date", "monthly_rent", "security_deposit", "status"],
		as_dict=True,
	)
	if not lease:
		frappe.throw(_("Lease Agreement not found."), frappe.DoesNotExistError)
	if lease.owner_company != portal_company and not has_cross_company_property_access(company=lease.owner_company):
		frappe.throw(_("Not permitted."), frappe.PermissionError)

	bills = frappe.get_all(
		"Tenant Monthly Bill",
		filters={"lease_agreement": lease_name, "docstatus": 1},
		fields=["name", "posting_date", "billing_month", "rent_amount", "eb_amount", "water_amount", "other_charges", "total_amount", "sales_invoice"],
		order_by="posting_date asc",
		ignore_permissions=True,
	)
	si_names = list({b.sales_invoice for b in bills if b.sales_invoice})
	si_outstanding = {}
	if si_names:
		for si in frappe.get_all(
			"Sales Invoice",
			filters={"name": ["in", si_names], "docstatus": 1},
			fields=["name", "outstanding_amount"],
			ignore_permissions=True,
		):
			si_outstanding[si.name] = flt(si.outstanding_amount)

	rows = []
	total_billed = 0.0
	total_paid = 0.0
	total_outstanding = 0.0
	for b in bills:
		tot = flt(b.total_amount)
		out = si_outstanding.get(b.sales_invoice, 0.0) if b.sales_invoice else 0.0
		paid = max(0.0, tot - out)
		total_billed += tot
		total_paid += paid
		total_outstanding += out
		rows.append({
			"date": str(b.posting_date),
			"month": b.billing_month,
			"bill": b.name,
			"invoice": b.sales_invoice or "",
			"billed": round(tot, 2),
			"paid": round(paid, 2),
			"outstanding": round(out, 2),
		})
	return {
		"ok": True,
		"lease": lease,
		"rows": rows,
		"total_billed": round(total_billed, 2),
		"total_paid": round(total_paid, 2),
		"total_outstanding": round(total_outstanding, 2),
		"deposit_refund_est": round(flt(lease.security_deposit) - total_outstanding, 2),
	}


# ---------- 4. Document Vault & Nominee Emergency Binder ----------
def _vault_key(company):
	return f"family_doc_vault::{company}"


@frappe.whitelist()
def get_vault_items():
	company, can_write = _resolve_portal_company()
	items = _read_dv_json(_vault_key(company), [])
	now_d = getdate(today())
	enriched = []
	for it in items:
		exp = it.get("expiry_date") or ""
		days_left = None
		if exp:
			try:
				days_left = (getdate(exp) - now_d).days
			except Exception as exc:
				frappe.logger("family_erp").warning(f"Invalid expiry date in household_ops: {exc}")
		enriched.append({**it, "days_left": days_left})
	enriched.sort(key=lambda x: (x.get("category") or "", x.get("title") or ""))
	return {
		"ok": True,
		"can_write": can_write,
		"items": enriched,
		"expiring_soon": sum(1 for x in enriched if x["days_left"] is not None and x["days_left"] <= 60),
	}


@frappe.whitelist(methods=["POST"])
def save_vault_item(item_json):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	data = json.loads(item_json) if isinstance(item_json, str) else (item_json or {})
	title = str(data.get("title") or "").strip()
	if not title:
		frappe.throw(_("Title is required."))
	vid = str(data.get("id") or "").strip() or uuid.uuid4().hex[:10]
	doc_url = str(data.get("doc_url") or "").strip()[:200]
	if doc_url and not (
		(doc_url.startswith("/") and not doc_url.startswith("//"))
		or doc_url.lower().startswith("http://")
		or doc_url.lower().startswith("https://")
	):
		frappe.throw(_("Invalid document URL. Only relative paths starting with '/' or http(s):// URLs are allowed."))
	entry = {
		"id": vid,
		"title": title[:80],
		"category": str(data.get("category") or "Insurance")[:40],
		"ref_hint": str(data.get("ref_hint") or "")[:60],
		"nominee": str(data.get("nominee") or "")[:60],
		"contact": str(data.get("contact") or "")[:60],
		"expiry_date": str(data.get("expiry_date") or "")[:10],
		"doc_url": doc_url,
		"notes": str(data.get("notes") or "")[:200],
	}
	def _updater(cur):
		items = cur if isinstance(cur, list) else []
		for i, ex in enumerate(items):
			if ex.get("id") == vid:
				items[i] = entry
				return items
		items.append(entry)
		return items

	_locked_update_default_json(_vault_key(company), _updater, default=[])
	return {"ok": True, "item": entry}


@frappe.whitelist(methods=["POST"])
def delete_vault_item(item_id):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	target_id = str(item_id or "").strip()
	_locked_update_default_json(
		_vault_key(company),
		lambda cur: [x for x in (cur if isinstance(cur, list) else []) if x.get("id") != target_id],
		default=[],
	)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def upload_vault_file(filename, content_base64):
	"""Upload a private File attachment for the Document Vault and return its private file_url."""
	import base64
	import binascii
	from family_erp.api.portal import ALLOWED_ATTACHMENT_EXTS

	_company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	clean_name = os.path.basename(str(filename or "document.pdf")).strip() or "document.pdf"
	ext = os.path.splitext(clean_name)[1].lower()
	if not ext or ext not in ALLOWED_ATTACHMENT_EXTS:
		frappe.throw(_("Unsupported file type: {0}").format(ext or "(none)"))
	raw_b64 = str(content_base64 or "").split(",")[-1]
	if len(raw_b64) > 14 * 1024 * 1024:
		frappe.throw(_("File exceeds 10 MB limit."))
	try:
		content = base64.b64decode(raw_b64, validate=True)
	except (binascii.Error, ValueError):
		frappe.throw(_("Invalid base64 file content."))
	if not content:
		frappe.throw(_("Uploaded file is empty."))
	if len(content) > 10 * 1024 * 1024:
		frappe.throw(_("File exceeds 10 MB limit."))
	fdoc = frappe.get_doc({
		"doctype": "File",
		"file_name": clean_name,
		"content": content,
		"is_private": 1,
	})
	fdoc.flags.ignore_permissions = True
	fdoc.insert()
	return {"ok": True, "file_url": fdoc.file_url, "file_name": fdoc.file_name}


# ---------- 5. 1-Click Rule Learning from Inline Correction ----------
@frappe.whitelist(methods=["POST"])
def quick_learn_rule(narration, account, tx_type="Expense"):
	"""Create a Family Automation Rule from a clean merchant token extracted from an inline correction."""
	from family_erp.api.planning import normalize_merchant
	from family_erp.api.portal_common import require_rules_manager
	from family_erp.utils.rules_engine import clear_rules_cache

	from family_erp.utils.family_group import get_family_group_for_company

	company = require_rules_manager()
	fg = get_family_group_for_company(company)
	fg_name = fg.name if fg else None
	token = normalize_merchant(narration)
	if not token or token == "Unspecified" or len(token) < 3:
		frappe.throw(_("Could not extract a reliable keyword from narration."))
	acct_info = frappe.db.get_value("Account", account, ["company", "is_group", "disabled"], as_dict=True) if account else None
	if not acct_info or acct_info.company != company or acct_info.is_group or acct_info.disabled:
		frappe.throw(_("Select a valid active leaf account in your company."))
	title = f"Auto: {token} → {account.split(' - ')[0]}"[:80]
	dup_filters = {"title": title}
	if fg_name:
		dup_filters["family_group"] = fg_name
	if frappe.db.exists("Family Automation Rule", dup_filters):
		return {"ok": True, "existing": True, "keyword": token, "title": title}
	rg_filters = {"is_active": 1}
	if fg_name:
		rg_filters["family_group"] = fg_name
	rule_group = frappe.db.get_value("Family Rule Group", rg_filters, "name") or frappe.db.get_value(
		"Family Rule Group", {"family_group": fg_name} if fg_name else {}, "name"
	)
	if not rule_group:
		grp_doc = frappe.new_doc("Family Rule Group")
		grp_doc.title = "Auto Learned"
		grp_doc.is_active = 1
		if fg_name:
			grp_doc.family_group = fg_name
		grp_doc.flags.ignore_permissions = True
		grp_doc.insert()
		rule_group = grp_doc.name
	action_type = "set_source_account" if str(tx_type or "").strip() == "Income" else "set_destination_account"
	doc_payload = {
		"doctype": "Family Automation Rule",
		"title": title,
		"rule_group": rule_group,
		"is_active": 1,
		"triggers": [{"trigger_type": "description_contains", "trigger_value": token}],
		"actions": [{"action_type": action_type, "action_value": account}],
	}
	if fg_name:
		doc_payload["family_group"] = fg_name
	doc = frappe.get_doc(doc_payload)
	doc.flags.ignore_permissions = True
	doc.insert()
	clear_rules_cache(family_group=fg_name)
	return {"ok": True, "created": True, "name": doc.name, "keyword": token, "title": title}


# ---------- 6. Income Stability, Vacancy Stress Test & FIRE Projection ----------
@frappe.whitelist()
def get_income_stability_report(fy=None, vacant_months=3):
	"""Classify FY Income into Salary / Rental / Interest & Cashback / Other and compute rent vacancy stress."""
	company, _can_write = _resolve_portal_company()
	fy_label, start_dt, end_dt = _parse_fy(fy)
	rows = frappe.db.sql(
		"""SELECT acc.account_name, ROUND(SUM(gle.credit - gle.debit), 2) AS amt
		   FROM `tabGL Entry` gle INNER JOIN `tabAccount` acc ON acc.name = gle.account
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND gle.voucher_type != 'Period Closing Voucher'
		     AND acc.root_type = 'Income' AND gle.posting_date BETWEEN %s AND %s
		   GROUP BY acc.account_name""",
		(company, start_dt, end_dt),
		as_dict=True,
	)
	streams = {"Salary": 0.0, "Rental": 0.0, "Interest / Cashback": 0.0, "Other": 0.0}
	for r in rows:
		amt = flt(r.amt)
		if amt <= 0:
			continue
		ln = str(r.account_name or "").lower()
		if any(k in ln for k in ("salary", "pay", "wages")):
			streams["Salary"] += amt
		elif any(k in ln for k in ("rent", "lease")):
			streams["Rental"] += amt
		elif any(k in ln for k in ("interest", "cashback", "refund", "dividend")):
			streams["Interest / Cashback"] += amt
		else:
			streams["Other"] += amt
	total = sum(streams.values())
	t_d = getdate(today())
	fy_start_d = getdate(start_dt)
	fy_end_d = getdate(end_dt)
	if t_d < fy_end_d and t_d >= fy_start_d:
		elapsed_months = max(1, (t_d.year - fy_start_d.year) * 12 + (t_d.month - fy_start_d.month) + 1)
	else:
		elapsed_months = 12
	avg_mo_rent = streams["Rental"] / float(elapsed_months)
	active_unit_count = frappe.db.count("Lease Agreement", {"owner_company": company, "status": "Active"})
	if not active_unit_count:
		rent_rules = frappe.get_all(
			"Family Recurring Rule",
			filters={"company": company, "is_active": 1, "tx_type": "Income"},
			fields=["rule_name"],
			ignore_permissions=True,
		)
		active_unit_count = sum(1 for r in rent_rules if "rent" in str(r.rule_name or "").lower())
	active_unit_count = max(1, active_unit_count)
	v_months = max(1, min(12, cint(vacant_months or 3)))
	vacancy_hit = round((avg_mo_rent / float(active_unit_count)) * v_months, 2)
	return {
		"ok": True,
		"fy": fy_label,
		"elapsed_months": elapsed_months,
		"active_unit_count": active_unit_count,
		"streams": [{"stream": k, "amount": round(v, 2), "pct": round((v / total) * 100, 1) if total > 0 else 0.0} for k, v in streams.items()],
		"total_income": round(total, 2),
		"vacancy_months": v_months,
		"vacancy_hit_one_unit": vacancy_hit,
	}


@frappe.whitelist()
def get_fire_projection(monthly_expense=0, swr_pct=4.0, return_pct=10.0, inflation_pct=6.0, monthly_savings=None, lookback_months=12):
	"""Compute FIRE Target Corpus, passive rent coverage, and years to financial independence."""
	from family_erp.api.planning import predict_monthly_expense
	from family_erp.api.strategic import get_manual_holdings

	company, _can_write = _resolve_portal_company()
	lb_months = max(3, min(24, cint(lookback_months or 12)))
	m_exp = flt(monthly_expense)
	exp_basis_label = "manual"
	actual_months = lb_months
	if m_exp <= 0:
		# Use trailing full completed calendar months (default 12m) average so annual bills
		# (school fees, taxes, insurance, TDS) are smoothed into the FIRE burn basis.
		t_d = getdate(today())
		end_prev = add_days(t_d.replace(day=1), -1)
		start_lb = add_months(t_d.replace(day=1), -lb_months)
		exp_rows = frappe.db.sql(
			"""SELECT YEAR(gle.posting_date) AS yr, MONTH(gle.posting_date) AS mo,
			          SUM(gle.debit - gle.credit) AS net_exp
			   FROM `tabGL Entry` gle INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company = %s AND gle.is_cancelled = 0
			     AND gle.voucher_type != 'Period Closing Voucher'
			     AND acc.root_type = 'Expense'
			     AND gle.posting_date BETWEEN %s AND %s
			   GROUP BY YEAR(gle.posting_date), MONTH(gle.posting_date)""",
			(company, str(start_lb), str(end_prev)),
			as_dict=True,
		)
		if exp_rows:
			actual_months = len(exp_rows)
			m_exp = sum(flt(r.net_exp) for r in exp_rows) / float(actual_months)
			exp_basis_label = f"{actual_months}m avg"
		else:
			pred = predict_monthly_expense(lb_months)
			m_exp = flt(pred.get("unfiltered_median") or pred.get("avg_monthly") or pred.get("median_monthly") or 100000)
			exp_basis_label = f"{lb_months}m median"

	mh = get_manual_holdings()
	cur_nw = flt(mh.get("combined_net_worth") or 0)
	swr = max(1.0, min(8.0, flt(swr_pct or 4.0))) / 100.0
	real_ret = (flt(return_pct or 10.0) - flt(inflation_pct or 6.0)) / 100.0

	# Active monthly rental income reduces required corpus (rules + active leases)
	rent_rules = frappe.get_all(
		"Family Recurring Rule",
		filters={"company": company, "is_active": 1, "tx_type": "Income"},
		fields=["rule_name", "amount", "frequency", "repeat_interval"],
		ignore_permissions=True,
	)
	mo_rent = 0.0
	for r in rent_rules:
		if "rent" not in str(r.rule_name or "").lower():
			continue
		freq = (r.frequency or "").lower()
		interval = max(1, cint(r.repeat_interval or 1))
		if freq == "monthly":
			mo_rent += flt(r.amount) / interval
		elif freq == "yearly":
			mo_rent += flt(r.amount) / (12.0 * interval)
	if mo_rent <= 0:
		lease_rows = frappe.get_all(
			"Lease Agreement",
			filters={"owner_company": company, "status": "Active"},
			fields=["monthly_rent"],
			ignore_permissions=True,
		)
		mo_rent = sum(flt(l.monthly_rent) for l in lease_rows)
	net_mo_needed = max(0.0, m_exp - mo_rent)
	fire_target = round((net_mo_needed * 12.0) / swr, 2) if swr > 0 else 0.0
	full_fire_target = round((m_exp * 12.0) / swr, 2) if swr > 0 else 0.0
	pct_reached = round(max(0.0, min(100.0, (cur_nw / fire_target) * 100.0)), 1) if fire_target > 0 else 100.0

	# Estimate annual savings from caller override or recent FY surplus
	ann_savings = 0.0
	if monthly_savings not in (None, ""):
		ann_savings = flt(monthly_savings) * 12.0
	else:
		t_d = getdate(today())
		fy_start_yr = t_d.year if t_d.month >= 4 else t_d.year - 1
		fy_start = f"{fy_start_yr}-04-01"
		elapsed = max(1, (t_d.year - fy_start_yr) * 12 + (t_d.month - 4) + 1)
		ie = frappe.db.sql(
			"""SELECT acc.root_type, COALESCE(SUM(gle.credit - gle.debit), 0) AS cr_net
			   FROM `tabGL Entry` gle INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company = %s AND gle.is_cancelled = 0
			     AND gle.voucher_type != 'Period Closing Voucher'
			     AND gle.posting_date >= %s AND acc.root_type IN ('Income', 'Expense')
			   GROUP BY acc.root_type""",
			(company, fy_start),
			as_dict=True,
		)
		fy_surplus = sum(flt(r.cr_net) for r in ie)
		if fy_surplus > 0:
			ann_savings = (fy_surplus / float(elapsed)) * 12.0

	unreachable = False
	if cur_nw >= fire_target:
		years_to_fire = 0
	elif real_ret <= 0 and ann_savings <= 0:
		years_to_fire = None
		unreachable = True
	else:
		years_to_fire = 0
		bal = cur_nw
		while bal < fire_target and years_to_fire < 80:
			bal = bal * (1.0 + real_ret) + ann_savings
			years_to_fire += 1
		if bal < fire_target:
			years_to_fire = None
			unreachable = True

	return {
		"ok": True,
		"combined_net_worth": round(cur_nw, 2),
		"monthly_expense_basis": round(m_exp, 2),
		"expense_basis_label": exp_basis_label,
		"lookback_months": actual_months,
		"monthly_passive_rent": round(mo_rent, 2),
		"annual_savings_basis": round(ann_savings, 2),
		"rent_covers_pct": round(min(100.0, (mo_rent / m_exp) * 100.0), 1) if m_exp > 0 else 0.0,
		"fire_target_with_rent": fire_target,
		"full_fire_target": full_fire_target,
		"pct_reached": pct_reached,
		"est_years_to_fire": years_to_fire,
		"fire_unreachable": unreachable,
	}


# ---------- 7. Data Integrity Health Check & Last Backup Badge ----------
@frappe.whitelist()
def run_health_check():
	"""One-click integrity scan across accounting, properties, statements, and backup recency."""
	company, _can_write = _resolve_portal_company()
	checks = []

	# 1. Draft / Future-dated JEs
	draft_cnt = frappe.db.count("Journal Entry", {"company": company, "docstatus": 0})
	future_cnt = frappe.db.count("Journal Entry", {"company": company, "docstatus": 1, "posting_date": [">", today()]})
	checks.append({"key": "draft_jes", "label": "Draft Journal Entries", "value": draft_cnt, "status": "ok" if draft_cnt == 0 else "warn", "hint": "Review and submit or delete drafts."})
	checks.append({"key": "future_jes", "label": "Future-Dated Submitted JEs", "value": future_cnt, "status": "ok" if future_cnt == 0 else "info", "hint": "Included in Cash Flow Forecast."})

	# 2. Properties missing Cost Center / Tax ID / EB meters
	from family_erp.setup.tenant_permissions import get_property_accessible_companies

	allowed_prop_cos = get_property_accessible_companies()
	prop_filters = {} if allowed_prop_cos is None else ({"owner_company": ["in", allowed_prop_cos]} if allowed_prop_cos else {"owner_company": company})
	props = frappe.get_list("Property", filters=prop_filters, fields=["name", "cost_center", "property_tax_assessment_no"], limit_page_length=200)
	miss_cc = sum(1 for p in props if not p.cost_center)
	miss_tax = sum(1 for p in props if not p.property_tax_assessment_no)
	checks.append({"key": "prop_missing_cc", "label": "Properties missing Cost Center", "value": miss_cc, "status": "ok" if miss_cc == 0 else "warn", "hint": "Needed for per-property Tax/Maint tracking."})
	checks.append({"key": "prop_missing_tax", "label": "Properties missing Property Tax No", "value": miss_tax, "status": "ok" if miss_tax == 0 else "info", "hint": "Add inside Property Edit modal."})

	# 3. Unmatched statement logs older than 7 days
	d7 = str(add_days(getdate(today()), -7))
	old_unmatched = frappe.db.count("Email Statement Log", {"company": company, "status": "Unmatched", "received_on": ["<", d7]})
	checks.append({"key": "unmatched_emails", "label": "Unmatched Emails (>7 days old)", "value": old_unmatched, "status": "ok" if old_unmatched == 0 else "warn", "hint": "Use Clear Noise or create a Statement Email Rule."})

	# 4. Negative bank balances across companies (excluding clearing, wallets, and family mirror settlement accounts)
	from family_erp.utils.family_group import get_group_primary_company

	primary_co = get_group_primary_company(company)
	neg_comps = []
	check_cos = (
		frappe.get_all("Company", pluck="name", ignore_permissions=True)
		if allowed_prop_cos is None
		else (allowed_prop_cos or [company])
	)
	for c in check_cos:
		extra_filter = "AND acc.account_name != 'Personal Bank / Cash'" if c != primary_co else ""
		bal = flt(frappe.db.sql(
			f"""SELECT COALESCE(SUM(gle.debit - gle.credit), 0)
			    FROM `tabGL Entry` gle INNER JOIN `tabAccount` acc ON acc.name = gle.account
			    WHERE gle.company = %s AND gle.is_cancelled = 0
			      AND acc.account_type IN ('Bank', 'Cash') AND acc.is_group = 0
			      AND COALESCE(acc.parent_account, '') NOT LIKE '%%Wallets & Vouchers%%'
			      AND {LIQUID_ACCOUNT_NOT_CLEARING_SQL}
			      {extra_filter}""",
			(c,),
		)[0][0])
		if bal < 0:
			neg_comps.append(c)
	checks.append({"key": "neg_bank_companies", "label": "Companies with Negative Bank Balance", "value": len(neg_comps), "status": "ok" if not neg_comps else "warn", "hint": ", ".join(neg_comps) if neg_comps else "All positive (excludes family settlement mirror accounts)."})

	# 5. Error Log count (System Manager only — site-wide operational detail)
	if "System Manager" in set(frappe.get_roles(frappe.session.user)):
		err_cnt = frappe.db.count("Error Log")
		checks.append({"key": "error_logs", "label": "System Error Logs", "value": err_cnt, "status": "ok" if err_cnt == 0 else "warn", "hint": "Check /app/error-log if > 0."})

	# 6. Last backup timestamp (check site backup dir)
	last_backup = "Not found"
	try:
		bdir = frappe.get_site_path("private", "backups")
		if os.path.isdir(bdir):
			files = [os.path.join(bdir, f) for f in os.listdir(bdir) if f.endswith(".sql.gz")]
			if files:
				newest = max(files, key=os.path.getmtime)
				import datetime
				last_backup = datetime.datetime.fromtimestamp(os.path.getmtime(newest)).strftime("%Y-%m-%d %H:%M")
	except Exception as exc:
		frappe.logger("family_erp").warning(f"Failed to check last local DB backup: {exc}")
	checks.append({"key": "last_backup", "label": "Last Local DB Backup", "value": last_backup, "status": "ok" if last_backup != "Not found" else "warn", "hint": "Run bench backup periodically."})

	return {"ok": True, "checks": checks}


# ---------- 8. Global Deep Search (Transactions, TNEB Service Nos, Tenants) ----------
@frappe.whitelist()
def global_deep_search(query):
	"""Search individual Transactions, TNEB Service Nos, and Tenant names for Command Palette (⌘K)."""
	company, _can_write = _resolve_portal_company()
	q = str(query or "").strip()
	if len(q) < 2:
		return {"ok": True, "transactions": [], "meters": [], "tenants": []}
	like = f"%{_escape_like(q)}%"

	txs = frappe.db.sql(
		"""SELECT je.name, je.posting_date, COALESCE(je.user_remark, '') AS remark,
		          ROUND(SUM(jea.debit_in_account_currency), 2) AS amount
		   FROM `tabJournal Entry` je
		   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
		   WHERE je.company = %s AND je.docstatus = 1
		     AND (je.name LIKE %s ESCAPE '\\\\' OR COALESCE(je.user_remark, '') LIKE %s ESCAPE '\\\\')
		   GROUP BY je.name, je.posting_date, je.user_remark
		   ORDER BY je.posting_date DESC
		   LIMIT 8""",
		(company, like, like),
		as_dict=True,
	)

	from family_erp.setup.tenant_permissions import get_property_accessible_companies

	allowed_prop_cos = get_property_accessible_companies()
	tneb_filters = {} if allowed_prop_cos is None else ({"owner_company": ["in", allowed_prop_cos]} if allowed_prop_cos else {"owner_company": company})
	meters = frappe.get_list(
		"TNEB Meter Reading",
		filters={**tneb_filters, "service_no": ["like", like]},
		fields=["service_no", "property", "owner_company"],
		distinct=True,
		limit_page_length=6,
	)

	tenants = frappe.get_list(
		"Lease Agreement",
		filters={**tneb_filters, "tenant": ["like", like]},
		fields=["name", "tenant", "property", "monthly_rent"],
		limit_page_length=6,
	)
	return {"ok": True, "transactions": txs, "meters": meters, "tenants": tenants}
