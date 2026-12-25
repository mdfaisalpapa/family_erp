import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from family_erp.setup.permissions import (
	setup_family_portal_user_role,
	setup_family_viewer_role,
	setup_property_manager_role,
)


def after_install():
	custom_fields = {
		"Journal Entry": [
			{
				"fieldname": "firefly_journal_id",
				"label": "Firefly Journal ID",
				"fieldtype": "Data",
				"insert_after": "user_remark",
				"read_only": 1,
				"unique": 1,
			}
		],
		"Account": [
			{
				"fieldname": "card_last4_aliases",
				"label": "Card / Add-on Last 4 Aliases",
				"fieldtype": "Data",
				"insert_after": "account_number",
				"description": "Comma-separated last 4 digits of linked debit cards, add-on credit cards, or alternate suffixes that post to this account (e.g. 3815, 3449).",
			}
		],
	}
	create_custom_fields(custom_fields, update=True)
	setup_family_viewer_role()
	setup_family_portal_user_role()
	setup_property_manager_role()

