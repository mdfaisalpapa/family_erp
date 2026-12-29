# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Recurring rule CRUD, preview, run-now, skip, and delete APIs extracted from portal.py."""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, today

from family_erp.api.portal_common import (
	normalize_tx_type as _normalize_tx_type,
	parse_csv_list as _parse_csv_list,
	resolve_portal_company as _resolve_portal_company,
)


def _validate_account_belongs_to(account, company, label):
	from family_erp.api.portal import _validate_account_belongs_to as _v
	return _v(account, company, label)


RECURRING_RULE_FIELDS = [
	"name",
	"company",
	"rule_name",
	"is_active",
	"tx_type",
	"amount",
	"from_account",
	"to_account",
	"family_company",
	"family_tx_type",
	"description",
	"tags",
	"frequency",
	"repeat_interval",
	"day_of_month",
	"max_occurrences",
	"repetitions_done",
	"start_date",
	"end_date",
	"next_run_date",
	"last_run_date",
	"last_created_doctype",
	"last_created_docname",
]

RECURRING_EDITABLE_FIELDS = {
	"rule_name",
	"tx_type",
	"amount",
	"from_account",
	"to_account",
	"family_company",
	"family_tx_type",
	"description",
	"tags",
	"frequency",
	"repeat_interval",
	"day_of_month",
	"max_occurrences",
	"start_date",
	"end_date",
	"next_run_date",
	"is_active",
}


def _serialize_recurring_rule(row):
	return {
		"name": row.get("name"),
		"company": row.get("company"),
		"rule_name": row.get("rule_name") or "",
		"is_active": cint(row.get("is_active")),
		"tx_type": row.get("tx_type") or "Expense",
		"amount": flt(row.get("amount")),
		"from_account": row.get("from_account") or "",
		"to_account": row.get("to_account") or "",
		"family_company": row.get("family_company") or "",
		"family_tx_type": row.get("family_tx_type") or "",
		"description": row.get("description") or "",
		"tags": _parse_csv_list(row.get("tags")),
		"frequency": row.get("frequency") or "Monthly",
		"repeat_interval": max(cint(row.get("repeat_interval") or 1), 1),
		"day_of_month": cint(row.get("day_of_month")) or None,
		"max_occurrences": cint(row.get("max_occurrences")) or None,
		"repetitions_done": cint(row.get("repetitions_done")),
		"start_date": str(row.get("start_date")) if row.get("start_date") else "",
		"end_date": str(row.get("end_date")) if row.get("end_date") else "",
		"next_run_date": str(row.get("next_run_date")) if row.get("next_run_date") else "",
		"last_run_date": str(row.get("last_run_date")) if row.get("last_run_date") else "",
		"last_created_doctype": row.get("last_created_doctype") or "",
		"last_created_docname": row.get("last_created_docname") or "",
	}


def _validate_recurring_payload(company, tx_type, amount, from_account, to_account, family_company):
	if flt(amount) <= 0:
		frappe.throw(_("Amount must be greater than zero."))

	_validate_account_belongs_to(from_account, company, "From Account")
	if tx_type == "Family":
		from family_erp.utils.family_group import get_group_settings_for_company

		settings = get_group_settings_for_company(company)
		if company != settings.primary_company:
			frappe.throw(
				_("Inter-company Family Rules can only be created from {0}.").format(
					settings.primary_company
				),
				frappe.PermissionError,
			)
		mapped = [m.family_company for m in settings.company_mappings if m.family_company]
		if not family_company or family_company not in mapped:
			frappe.throw(_("Invalid Family Company '{0}'.").format(family_company or ""))
		if to_account:
			_validate_account_belongs_to(to_account, family_company, "Counterparty Account")
	else:
		if not to_account:
			frappe.throw(_("To Account is required."))
		_validate_account_belongs_to(to_account, company, "To Account")
		if from_account == to_account:
			frappe.throw(_("From Account and To Account cannot be the same."))


@frappe.whitelist()
def list_recurring_rules():
	"""Returns all Family Recurring Rule records for the user's locked Company."""
	company, can_write = _resolve_portal_company()
	rows = frappe.get_all(
		"Family Recurring Rule",
		filters={"company": company},
		fields=RECURRING_RULE_FIELDS,
		order_by="is_active desc, next_run_date asc, rule_name asc",
	)
	return {
		"items": [_serialize_recurring_rule(r) for r in rows],
		"can_write": can_write,
	}


@frappe.whitelist(methods=["POST"])
def create_recurring_rule(
	rule_name,
	tx_type,
	amount,
	from_account,
	frequency,
	start_date,
	to_account=None,
	family_company=None,
	family_tx_type=None,
	description=None,
	tags=None,
	end_date=None,
	repeat_interval=1,
	day_of_month=None,
	max_occurrences=None,
	is_active=1,
):
	"""Creates a Family Recurring Rule strictly scoped to the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	rule_name = (rule_name or "").strip()
	if not rule_name:
		frappe.throw(_("Rule Name is required."))

	tx_type = _normalize_tx_type(tx_type)
	if tx_type not in ("Expense", "Income", "Transfer", "Family"):
		frappe.throw(_("Invalid transaction type: {0}").format(tx_type))

	if frequency not in ("Daily", "Weekly", "Monthly", "Yearly"):
		frappe.throw(_("Invalid frequency: {0}").format(frequency))

	_validate_recurring_payload(company, tx_type, amount, from_account, to_account, family_company)

	start_str = str(getdate(start_date))
	end_str = str(getdate(end_date)) if end_date else None

	doc = frappe.new_doc("Family Recurring Rule")
	doc.company = company
	doc.rule_name = rule_name
	doc.is_active = cint(is_active)
	doc.tx_type = tx_type
	doc.amount = flt(amount)
	doc.from_account = from_account
	doc.to_account = to_account or None
	doc.family_company = family_company or None
	doc.family_tx_type = family_tx_type or None
	doc.description = (description or "").strip()
	doc.tags = ", ".join(_parse_csv_list(tags))
	doc.frequency = frequency
	doc.repeat_interval = max(cint(repeat_interval or 1), 1)
	doc.day_of_month = cint(day_of_month) or None
	doc.max_occurrences = cint(max_occurrences) or None
	doc.repetitions_done = 0
	doc.start_date = start_str
	doc.end_date = end_str
	doc.next_run_date = start_str
	doc.flags.ignore_permissions = True
	doc.insert()

	return _serialize_recurring_rule(doc.as_dict())


@frappe.whitelist(methods=["POST"])
def update_recurring_rule(name, **kwargs):
	"""Updates allowed fields on a Family Recurring Rule belonging to the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	doc = _get_company_recurring_rule(name, require_write=True, for_update=True)

	for key, val in kwargs.items():
		if key not in RECURRING_EDITABLE_FIELDS:
			continue
		if key == "rule_name":
			val = (val or "").strip()
			if not val:
				frappe.throw(_("Rule Name is required."))
		elif key == "tx_type":
			val = _normalize_tx_type(val)
			if val not in ("Expense", "Income", "Transfer", "Family"):
				frappe.throw(_("Invalid transaction type: {0}").format(val))
		elif key == "frequency":
			if val not in ("Daily", "Weekly", "Monthly", "Yearly"):
				frappe.throw(_("Invalid frequency: {0}").format(val))
		elif key == "amount":
			val = flt(val)
		elif key == "is_active":
			val = cint(val)
		elif key == "repeat_interval":
			val = max(cint(val or 1), 1)
		elif key in ("day_of_month", "max_occurrences"):
			val = cint(val) or None
		elif key == "tags":
			val = ", ".join(_parse_csv_list(val))
		elif key == "description":
			val = (val or "").strip()
		elif key == "start_date":
			if not val:
				continue
			val = str(getdate(val))
		elif key in ("end_date", "next_run_date"):
			val = str(getdate(val)) if val else None
		elif key in ("to_account", "family_company", "family_tx_type"):
			val = val or None
		doc.set(key, val)

	if doc.tx_type != "Family":
		doc.family_company = None
		doc.family_tx_type = None

	_validate_recurring_payload(
		company,
		doc.tx_type,
		doc.amount,
		doc.from_account,
		doc.to_account,
		doc.family_company,
	)

	doc.flags.ignore_permissions = True
	doc.save()

	return _serialize_recurring_rule(doc.as_dict())


@frappe.whitelist(methods=["POST"])
def toggle_recurring_rule(name, is_active=None):
	"""Toggles or sets is_active on a Family Recurring Rule belonging to the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	doc = _get_company_recurring_rule(name, require_write=True, for_update=True)

	doc.is_active = (0 if cint(doc.is_active) else 1) if is_active is None else cint(is_active)
	doc.flags.ignore_permissions = True
	doc.save()

	return _serialize_recurring_rule(doc.as_dict())


def _get_company_recurring_rule(name, require_write=False, for_update=False):
	company, can_write = _resolve_portal_company()
	if require_write and not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	if not name:
		frappe.throw(_("Recurring Rule '{0}' does not exist.").format(name))
	if for_update:
		locked = frappe.db.sql(
			"SELECT name, company FROM `tabFamily Recurring Rule` WHERE name = %s FOR UPDATE",
			(name,),
			as_dict=True,
		)
		if not locked:
			frappe.throw(_("Recurring Rule '{0}' does not exist.").format(name))
		if locked[0].company != company:
			frappe.throw(_("Recurring Rule does not belong to Company '{0}'.").format(company), frappe.PermissionError)
	elif not frappe.db.exists("Family Recurring Rule", name):
		frappe.throw(_("Recurring Rule '{0}' does not exist.").format(name))
	doc = frappe.get_doc("Family Recurring Rule", name)
	if doc.company != company:
		frappe.throw(_("Recurring Rule does not belong to Company '{0}'.").format(company), frappe.PermissionError)
	return doc


@frappe.whitelist()
def preview_recurring_rule(name, count=5):
	"""Dry-run preview of upcoming schedule dates and target transaction for a Family Recurring Rule."""
	from family_erp.recurring import preview_rule_schedule

	doc = _get_company_recurring_rule(name, require_write=False)
	return preview_rule_schedule(doc, count=count)


@frappe.whitelist(methods=["POST"])
def run_recurring_rule_now(name):
	"""Executes a Family Recurring Rule immediately for today and updates run tracking."""
	from family_erp.recurring import _should_deactivate, advance_run_date, execute_recurring_rule

	doc = _get_company_recurring_rule(name, require_write=True, for_update=True)
	run_dt = today()
	if not cint(doc.is_active):
		frappe.throw(_("Recurring Rule is inactive and cannot be executed."))
	if doc.end_date and getdate(run_dt) > getdate(doc.end_date):
		frappe.throw(_("Recurring Rule has passed its end date ({0}).").format(doc.end_date))
	if cint(doc.max_occurrences) > 0 and cint(doc.repetitions_done) >= cint(doc.max_occurrences):
		frappe.throw(_("Recurring Rule has reached its maximum occurrences ({0}).").format(doc.max_occurrences))
	import json as _json
	fo_raw = frappe.db.get_default(f"family_forecast_only_rules::{doc.company}")
	if fo_raw:
		try:
			fo_list = _json.loads(fo_raw) if isinstance(fo_raw, str) else fo_raw
			if isinstance(fo_list, list) and doc.name in fo_list:
				frappe.throw(_("This rule is marked Forecast-Only and cannot post transactions."))
		except (ValueError, TypeError):
			frappe.throw(_("Unable to verify Forecast-Only status for this rule; please retry."))
	if (
		doc.last_run_date
		and getdate(doc.last_run_date) == getdate(run_dt)
		and doc.last_created_doctype
		and doc.last_created_docname
		and frappe.db.exists({"doctype": doc.last_created_doctype, "name": doc.last_created_docname, "docstatus": ["!=", 2]})
	):
		frappe.throw(_("This recurring rule already ran today ({0} {1}).").format(doc.last_created_doctype, doc.last_created_docname))

	anchor_day = getdate(doc.start_date).day if doc.start_date else None
	created_doctype, created_name = execute_recurring_rule(doc, posting_date=run_dt)
	doc.last_run_date = run_dt
	doc.last_created_doctype = created_doctype
	doc.last_created_docname = created_name
	doc.repetitions_done = cint(doc.repetitions_done) + 1
	if not doc.next_run_date or getdate(doc.next_run_date) <= getdate(run_dt):
		next_dt = advance_run_date(
			doc.next_run_date or run_dt,
			doc.frequency,
			interval=doc.repeat_interval,
			day_of_month=doc.day_of_month,
			anchor_day=anchor_day,
		)
		guard = 0
		while getdate(next_dt) <= getdate(run_dt) and guard < 4000:
			guard += 1
			next_dt = advance_run_date(
				next_dt,
				doc.frequency,
				interval=doc.repeat_interval,
				day_of_month=doc.day_of_month,
				anchor_day=anchor_day,
			)
		doc.next_run_date = next_dt
	if _should_deactivate(doc, doc.next_run_date):
		doc.is_active = 0
	doc.flags.ignore_permissions = True
	doc.save()
	return {
		"rule": _serialize_recurring_rule(doc.as_dict()),
		"created_doctype": created_doctype,
		"created_name": created_name,
	}


@frappe.whitelist(methods=["POST"])
def skip_recurring_rule(name):
	"""Skips the current next_run_date and advances to the following scheduled date without posting."""
	from family_erp.recurring import _should_deactivate, advance_run_date

	doc = _get_company_recurring_rule(name, require_write=True, for_update=True)
	if not cint(doc.is_active):
		frappe.throw(_("Recurring Rule is inactive."))
	if doc.end_date and doc.next_run_date and getdate(doc.next_run_date) > getdate(doc.end_date):
		frappe.throw(_("Recurring Rule has passed its end date ({0}).").format(doc.end_date))
	if cint(doc.max_occurrences) > 0 and cint(doc.repetitions_done) >= cint(doc.max_occurrences):
		frappe.throw(_("Recurring Rule has reached its maximum occurrences ({0}).").format(doc.max_occurrences))

	anchor_day = getdate(doc.start_date).day if doc.start_date else None
	next_date = advance_run_date(
		doc.next_run_date or doc.start_date or today(),
		doc.frequency,
		interval=doc.repeat_interval,
		day_of_month=doc.day_of_month,
		anchor_day=anchor_day,
	)
	doc.next_run_date = next_date
	if _should_deactivate(doc, next_date):
		doc.is_active = 0
	doc.flags.ignore_permissions = True
	doc.save()
	return _serialize_recurring_rule(doc.as_dict())


@frappe.whitelist(methods=["POST"])
def delete_recurring_rule(name):
	"""Deletes a Family Recurring Rule belonging to the user's locked Company."""
	doc = _get_company_recurring_rule(name, require_write=True)
	frappe.delete_doc("Family Recurring Rule", doc.name, ignore_permissions=True)
	return {"status": "deleted", "name": name}
