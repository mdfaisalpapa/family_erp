import frappe
from family_erp.api.portal_common import resolve_portal_company


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/family/quick"
		raise frappe.Redirect
	company, can_write = resolve_portal_company()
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
	context.bank_accounts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "disabled": 0, "account_type": ["in", ["Bank", "Cash"]]},
		fields=["name", "account_name"],
		order_by="account_name asc",
		limit_page_length=100,
	)
