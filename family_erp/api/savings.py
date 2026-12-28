# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt

from family_erp.api.portal_common import (
	is_clearing_account_name as _is_clearing_account_name,
	parse_json_dict as _parse_json_dict,
	resolve_portal_company as _resolve_portal_company,
	validate_account_belongs_to as _validate_account_belongs_to,
)


@frappe.whitelist()
def get_savings_goals():
	"""Return active Family Savings Goals (Piggy Banks) with live linked account balances and available funds."""
	company, can_write = _resolve_portal_company()

	goals = frappe.get_list(
		"Family Savings Goal",
		filters={"company": company, "is_active": 1},
		fields=[
			"name",
			"goal_name",
			"linked_account",
			"target_amount",
			"current_amount",
			"target_date",
			"notes",
		],
		order_by="target_date asc, goal_name asc",
		limit_page_length=100,
	)

	accounts = [
		a for a in frappe.get_all(
			"Account",
			filters={"company": company, "is_group": 0, "account_type": ["in", ["Bank", "Cash"]]},
			fields=["name", "account_name", "account_type"],
			order_by="account_name asc",
			limit_page_length=200,
		)
		if not _is_clearing_account_name(a.account_name)
	]

	acct_names = list({g.linked_account for g in goals if g.linked_account} | {a.name for a in accounts})
	balances = {}
	if acct_names:
		for row in frappe.db.sql(
			"""SELECT account, COALESCE(SUM(debit - credit), 0) AS bal
			   FROM `tabGL Entry`
			   WHERE company = %s AND is_cancelled = 0 AND account IN %s
			   GROUP BY account""",
			(company, tuple(acct_names)),
			as_dict=True,
		):
			balances[row.account] = round(flt(row.bal or 0), 2)

	allocated_by_acct = {}
	for g in goals:
		allocated_by_acct[g.linked_account] = round(
			allocated_by_acct.get(g.linked_account, 0.0) + flt(g.current_amount or 0), 2
		)

	out_goals = []
	total_saved = 0.0
	total_target = 0.0
	for g in goals:
		cur = round(flt(g.current_amount or 0), 2)
		tgt = round(flt(g.target_amount or 0), 2)
		acct_bal = balances.get(g.linked_account, 0.0)
		acct_alloc = allocated_by_acct.get(g.linked_account, 0.0)
		total_saved += cur
		total_target += tgt
		out_goals.append(
			{
				"name": g.name,
				"goal_name": g.goal_name,
				"linked_account": g.linked_account,
				"target_amount": tgt,
				"current_amount": cur,
				"remaining_amount": round(max(0.0, tgt - cur), 2),
				"pct": round(min(100.0, (cur / tgt * 100.0) if tgt > 0 else 0.0), 1),
				"target_date": str(g.target_date) if g.target_date else "",
				"notes": g.notes or "",
				"account_balance": acct_bal,
				"account_available": round(acct_bal - acct_alloc, 2),
			}
		)

	for a in accounts:
		bal = balances.get(a.name, 0.0)
		a["balance"] = bal
		a["available"] = round(bal - allocated_by_acct.get(a.name, 0.0), 2)

	return {
		"ok": True,
		"company": company,
		"can_write": can_write,
		"goals": out_goals,
		"accounts": accounts,
		"summary": {
			"count": len(out_goals),
			"total_saved": round(total_saved, 2),
			"total_target": round(total_target, 2),
		},
	}


@frappe.whitelist(methods=["POST"])
def save_savings_goal(goal_data):
	"""Create or update a Family Savings Goal strictly scoped to the user's locked company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	data = _parse_json_dict(goal_data)
	goal_name_id = (data.get("name") or "").strip()
	title = (data.get("goal_name") or "").strip()
	linked_account = (data.get("linked_account") or "").strip()
	target_amount = flt(data.get("target_amount") or 0)
	current_amount = flt(data.get("current_amount") or 0)

	if not title:
		frappe.throw(_("Goal name is required."))
	if target_amount <= 0:
		frappe.throw(_("Target amount must be greater than zero."))
	if not linked_account:
		frappe.throw(_("Linked bank/cash account is required."))
	_validate_account_belongs_to(linked_account, company, "Linked Account")
	acct_meta = frappe.db.get_value(
		"Account", linked_account, ["account_type", "account_name"], as_dict=True
	)
	if not acct_meta or acct_meta.account_type not in ("Bank", "Cash") or _is_clearing_account_name(acct_meta.account_name):
		frappe.throw(_("Linked account must be a non-clearing Bank or Cash account."))

	if goal_name_id:
		if not frappe.db.exists("Family Savings Goal", goal_name_id):
			frappe.throw(_("Savings Goal not found."), frappe.DoesNotExistError)
		doc = frappe.get_doc("Family Savings Goal", goal_name_id)
		if doc.company != company:
			frappe.throw(_("Savings Goal belongs to another company."), frappe.PermissionError)
	else:
		doc = frappe.new_doc("Family Savings Goal")
		doc.company = company

	doc.goal_name = title
	doc.linked_account = linked_account
	doc.target_amount = target_amount
	doc.current_amount = max(0.0, current_amount)
	doc.target_date = (data.get("target_date") or "").strip() or None
	doc.notes = (data.get("notes") or "").strip()
	doc.is_active = 1
	doc.save()
	return {"ok": True, "name": doc.name}


@frappe.whitelist(methods=["POST"])
def adjust_savings_goal(name, delta):
	"""Add (positive delta) or withdraw (negative delta) virtual funds on a Family Savings Goal."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	clean_name = (name or "").strip()
	if not clean_name or not frappe.db.exists("Family Savings Goal", clean_name):
		frappe.throw(_("Savings Goal not found."), frappe.DoesNotExistError)
	row = frappe.db.sql(
		"SELECT company, current_amount FROM `tabFamily Savings Goal` WHERE name = %s FOR UPDATE",
		(clean_name,),
		as_dict=True,
	)
	if not row:
		frappe.throw(_("Savings Goal not found."), frappe.DoesNotExistError)
	if row[0].company != company:
		frappe.throw(_("Savings Goal belongs to another company."), frappe.PermissionError)

	new_amt = round(max(0.0, flt(row[0].current_amount) + flt(delta or 0)), 2)
	frappe.db.set_value("Family Savings Goal", clean_name, "current_amount", new_amt)
	return {"ok": True, "name": clean_name, "current_amount": new_amt}


@frappe.whitelist(methods=["POST"])
def delete_savings_goal(name):
	"""Delete a Family Savings Goal belonging to the user's locked company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	clean_name = (name or "").strip()
	if not clean_name or not frappe.db.exists("Family Savings Goal", clean_name):
		frappe.throw(_("Savings Goal not found."), frappe.DoesNotExistError)
	if frappe.db.get_value("Family Savings Goal", clean_name, "company") != company:
		frappe.throw(_("Savings Goal belongs to another company."), frappe.PermissionError)
	frappe.delete_doc("Family Savings Goal", clean_name)
	return {"ok": True}
