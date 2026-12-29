# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _
from family_erp.utils.tags import parse_tags


LIQUID_ACCOUNT_NOT_CLEARING_SQL = (
	"acc.account_name NOT LIKE 'Due from %%' AND acc.account_name NOT LIKE 'Due to %%'"
)


def is_clearing_account_name(account_name):
	name = (account_name or "").strip()
	return name.startswith("Due from") or name.startswith("Due to")


def escape_like(value):
	"""Escape SQL LIKE wildcards (\\, %, _) for use with ESCAPE '\\\\'."""
	s = str(value or "")
	return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def locked_update_default_json(key, updater, default=None, parent="__default"):
	"""Atomically read-modify-write a JSON value in tabDefaultValue using SELECT ... FOR UPDATE."""
	fallback = (lambda: default()) if callable(default) else (lambda: json.loads(json.dumps(default if default is not None else {})))
	rows = frappe.db.sql(
		"""SELECT defvalue FROM `tabDefaultValue`
		   WHERE parent = %s AND defkey = %s
		   ORDER BY creation DESC LIMIT 1 FOR UPDATE""",
		(parent, key),
		as_dict=True,
	)
	if rows and rows[0].get("defvalue"):
		try:
			current = json.loads(rows[0]["defvalue"])
		except (ValueError, TypeError):
			current = fallback()
	else:
		current = fallback()
	updated = updater(current)
	frappe.db.set_default(key, json.dumps(updated), parent=parent)
	return updated


def resolve_portal_company():
	"""
	Resolves the authenticated user's locked Company and write capability.
	- Rejects Guest with PermissionError.
	- System Manager without Company User Permission may select via ?company= (defaults to primary_company).
	- All other users are hard-locked to their Company User Permission[0].
	Returns (company, can_write).
	"""
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Authentication required."), frappe.PermissionError)

	user_roles = set(frappe.get_roles(user))
	is_system_manager = "System Manager" in user_roles

	user_allowed_companies = frappe.get_all(
		"User Permission",
		filters={"user": user, "allow": "Company", "apply_to_all_doctypes": 1},
		pluck="for_value",
		order_by="is_default DESC, creation ASC",
	)

	try:
		form_dict = frappe.form_dict or {}
	except RuntimeError:
		form_dict = {}

	if is_system_manager and not user_allowed_companies:
		company = form_dict.get("company")
		if not company:
			from family_erp.utils.family_group import get_group_primary_company, get_group_settings_for_company

			company = get_group_primary_company()
			if not company:
				settings = get_group_settings_for_company()
				if settings and settings.company_mappings:
					company = settings.company_mappings[0].family_company
			if not company:
				company = "Faisal Household"
	else:
		if not user_allowed_companies:
			frappe.throw(_("No Company User Permission linked to your account."), frappe.PermissionError)
		req_company = form_dict.get("company")
		if req_company and req_company in user_allowed_companies:
			company = req_company
		elif req_company:
			# Allow a Family Group Head to switch into consenting member companies within their own group
			from family_erp.utils.family_group import get_head_manageable_companies

			if req_company in get_head_manageable_companies(user):
				company = req_company
			else:
				frappe.throw(
					_("You do not have access to Company '{0}'.").format(req_company),
					frappe.PermissionError,
				)
		else:
			company = user_allowed_companies[0]

	if not frappe.db.exists("Company", company):
		frappe.throw(_("Company '{0}' does not exist.").format(company), frappe.ValidationError)

	can_write = ("Family Portal User" in user_roles) or is_system_manager
	return company, can_write


def require_portal_write(msg=None):
	"""Returns the locked Company if caller has portal write access; raises PermissionError otherwise."""
	company, can_write = resolve_portal_company()
	if not can_write:
		frappe.throw(
			_(msg or "You do not have write permission on this portal."),
			frappe.PermissionError,
		)
	return company


def require_system_manager(msg=None):
	"""Restricts global/cross-company operations to System Manager; returns resolved Company."""
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Authentication required."), frappe.PermissionError)
	if "System Manager" not in set(frappe.get_roles(user)):
		frappe.throw(
			_(msg or "Only System Managers can manage global automation rules."),
			frappe.PermissionError,
		)
	company, _can_write = resolve_portal_company()
	return company


def require_rules_manager(msg=None):
	"""Allows System Manager OR a write-enabled Family Portal User on their Family Group's primary
	company (or a Group Head managing a consenting member company of their own group).
	Blocks Guest, read-only Family Viewer, and non-Head member company users from group rules."""
	company, can_write = resolve_portal_company()
	user = frappe.session.user
	roles = set(frappe.get_roles(user))
	if "System Manager" in roles:
		return company
	from family_erp.utils.family_group import get_family_group_for_company, get_group_primary_company, is_group_head

	primary_company = get_group_primary_company(company=company)
	if can_write and primary_company and company == primary_company:
		return company
	fg = get_family_group_for_company(company)
	if can_write and fg and is_group_head(user, fg):
		return company
	frappe.throw(
		_(msg or "Only System Managers or the primary household administrator can access automation rules."),
		frappe.PermissionError,
	)


def parse_csv_list(raw, split_newlines=False):
	return parse_tags(raw, split_newlines=split_newlines)


def normalize_tx_type(tx_type):
	val = (tx_type or "").strip()
	if val == "Withdrawal":
		return "Expense"
	if val == "Deposit":
		return "Income"
	return val


def classify_account_group(acc):
	acc_type = acc.get("account_type") or ""
	acc_name = acc.get("account_name") or ""
	parent_acc = acc.get("parent_account") or ""
	root_type = acc.get("root_type") or ""

	if "Wallets & Vouchers" in parent_acc:
		return "Wallet"
	if is_clearing_account_name(acc_name):
		return "Family Clearing"
	if acc_type in ("Bank", "Cash"):
		return acc_type
	if "Credit Card" in acc_name or "Credit Card" in parent_acc:
		return "Credit Card"
	if root_type == "Asset" and ("Investment" in parent_acc or acc_name.startswith("Investment")):
		return "Investment"
	return root_type or "Other"


def is_liquid_account(row):
	acc_type = row.get("account_type") or ""
	acc_name = row.get("account_name") or ""
	parent_acc = row.get("parent_account") or ""
	if is_clearing_account_name(acc_name):
		return False
	return acc_type in ("Bank", "Cash") or "Credit Card" in acc_name or "Credit Card" in parent_acc


def parse_json_dict(raw):
	if raw is None:
		return {}
	if isinstance(raw, str):
		parsed = frappe.parse_json(raw)
		return parsed if isinstance(parsed, dict) else {}
	if isinstance(raw, dict):
		return raw
	return {}


def validate_account_belongs_to(account, expected_company, label):
	if not account:
		frappe.throw(_("{0} is required.").format(label))
	row = frappe.db.get_value(
		"Account",
		account,
		["name", "company", "is_group", "root_type"],
		as_dict=True,
	)
	if not row:
		frappe.throw(_("{0} '{1}' does not exist.").format(label, account))
	if row.is_group:
		frappe.throw(_("{0} '{1}' cannot be a group account.").format(label, account))
	if row.company != expected_company:
		frappe.throw(_("{0} '{1}' does not belong to {2}.").format(label, account, expected_company), frappe.PermissionError)
	return row
