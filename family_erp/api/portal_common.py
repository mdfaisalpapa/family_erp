# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from family_erp.utils.tags import parse_tags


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
	if not user_allowed_companies:
		user_allowed_companies = frappe.get_all(
			"User Permission",
			filters={"user": user, "allow": "Company"},
			pluck="for_value",
			order_by="is_default DESC, creation ASC",
		)

	if is_system_manager and not user_allowed_companies:
		company = frappe.form_dict.get("company")
		if not company:
			settings = frappe.get_single("Family Accounting Settings")
			company = settings.primary_company
			if not company and settings.company_mappings:
				company = settings.company_mappings[0].family_company
			if not company:
				company = "Faisal Household"
	else:
		if not user_allowed_companies:
			frappe.throw(_("No Company User Permission linked to your account."), frappe.PermissionError)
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
	if acc_type in ("Bank", "Cash"):
		return acc_type
	if "Credit Card" in acc_name or "Credit Card" in parent_acc:
		return "Credit Card"
	if acc_name.startswith("Due from") or acc_name.startswith("Due to"):
		return "Family Clearing"
	if root_type == "Asset" and ("Investment" in parent_acc or acc_name.startswith("Investment")):
		return "Investment"
	return root_type or "Other"


def is_liquid_account(row):
	acc_type = row.get("account_type") or ""
	acc_name = row.get("account_name") or ""
	parent_acc = row.get("parent_account") or ""
	return acc_type in ("Bank", "Cash") or "Credit Card" in acc_name or "Credit Card" in parent_acc


def parse_json_dict(raw):
	if raw is None:
		return {}
	if isinstance(raw, str):
		return frappe.parse_json(raw) or {}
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
