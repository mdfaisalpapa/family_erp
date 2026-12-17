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

	if acc_type in ("Bank", "Cash"):
		return acc_type
	if "Credit Card" in acc_name or "Credit Card" in parent_acc:
		return "Credit Card"
	if acc_name.startswith("Due from") or acc_name.startswith("Due to"):
		return "Family Clearing"
	return root_type or "Other"


def is_liquid_account(row):
	acc_type = row.get("account_type") or ""
	acc_name = row.get("account_name") or ""
	parent_acc = row.get("parent_account") or ""
	return acc_type in ("Bank", "Cash") or "Credit Card" in acc_name or "Credit Card" in parent_acc
