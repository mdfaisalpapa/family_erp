# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt


class FamilySavingsGoal(Document):
	def validate(self):
		if flt(self.target_amount) <= 0:
			frappe.throw(_("Target Amount must be greater than zero."))
		if flt(self.current_amount) < 0:
			frappe.throw(_("Saved Amount cannot be negative."))
		if self.linked_account:
			acc_meta = frappe.db.get_value(
				"Account", self.linked_account, ["company", "is_group"], as_dict=True
			)
			if not acc_meta:
				frappe.throw(_("Linked Account '{0}' does not exist.").format(self.linked_account))
			if acc_meta.is_group:
				frappe.throw(_("Linked Account '{0}' cannot be a group account.").format(self.linked_account))
			if acc_meta.company != self.company:
				frappe.throw(_("Linked Account must belong to the same company."))
