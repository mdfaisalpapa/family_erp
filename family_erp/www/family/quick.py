import frappe
from family_erp.api.portal_common import is_liquid_account, resolve_portal_company


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/family/quick"
		raise frappe.Redirect
	try:
		company, can_write = resolve_portal_company()
	except frappe.PermissionError:
		frappe.local.flags.redirect_location = "/family/signup"
		raise frappe.Redirect
	context.no_cache = 1
	context.company = company
	context.can_write = can_write
	context.csrf_token = frappe.sessions.get_csrf_token()
	context.expense_accounts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "disabled": 0, "root_type": "Expense"},
		fields=["name", "account_name"],
		order_by="account_name asc",
		limit_page_length=200,
	)
	all_accounts = frappe.get_all(
		"Account",
		filters={
			"company": company,
			"is_group": 0,
			"disabled": 0,
			"root_type": ["in", ["Asset", "Liability"]],
		},
		fields=["name", "account_name", "account_type", "parent_account"],
		order_by="account_name asc",
		limit_page_length=0,
	)
	context.bank_accounts = [
		{"name": a.name, "account_name": a.account_name}
		for a in all_accounts
		if is_liquid_account(a)
	][:100]
