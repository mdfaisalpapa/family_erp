import frappe
from frappe.model.document import Document


class StatementStagedRow(Document):
	pass


def on_doctype_update():
	frappe.db.add_index("Statement Staged Row", ["reference_no", "target_account"])
