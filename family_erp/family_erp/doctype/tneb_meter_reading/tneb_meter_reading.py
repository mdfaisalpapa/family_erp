# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class TNEBMeterReading(Document):
	def before_validate(self):
		if not self.reading_key and self.service_no and self.assessment_date:
			self.reading_key = f"{str(self.service_no).strip()}-{str(self.assessment_date).strip()}"
		if not self.owner_company and self.property:
			self.owner_company = frappe.db.get_value("Property", self.property, "owner_company")
		for fld in ("units_consumed", "amount_to_be_paid", "amount_paid", "kwh_reading"):
			if getattr(self, fld, None) is not None and float(getattr(self, fld) or 0) < 0:
				frappe.throw(f"{fld.replace('_', ' ').title()} cannot be negative.")
