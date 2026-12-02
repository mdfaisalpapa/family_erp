# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate


class FamilyRecurringRule(Document):
	def validate(self):
		if flt(self.amount) <= 0:
			frappe.throw(_("Amount must be greater than zero."))

		if not self.next_run_date:
			self.next_run_date = self.start_date

		if self.end_date and getdate(self.end_date) < getdate(self.start_date):
			frappe.throw(_("End Date cannot be before Start Date."))

		from_company = frappe.db.get_value("Account", self.from_account, "company")
		if from_company != self.company:
			frappe.throw(
				_("From Account \x27{0}\x27 does not belong to Company \x27{1}\x27.").format(
					self.from_account, self.company
				)
			)

		if self.tx_type == "Family":
			if not self.family_company:
				frappe.throw(_("Family Company is required for Family recurring rules."))
			if self.family_company == self.company:
				frappe.throw(_("Company and Family Company cannot be the same."))
			if self.to_account:
				to_company = frappe.db.get_value("Account", self.to_account, "company")
				if to_company != self.family_company:
					frappe.throw(
						_("To Account \x27{0}\x27 does not belong to Family Company \x27{1}\x27.").format(
							self.to_account, self.family_company
						)
					)
		else:
			if not self.to_account:
				frappe.throw(_("To Account is required."))
			if self.to_account == self.from_account:
				frappe.throw(_("From Account and To Account cannot be the same."))
			to_company = frappe.db.get_value("Account", self.to_account, "company")
			if to_company != self.company:
				frappe.throw(
					_("To Account \x27{0}\x27 does not belong to Company \x27{1}\x27.").format(
						self.to_account, self.company
					)
				)
