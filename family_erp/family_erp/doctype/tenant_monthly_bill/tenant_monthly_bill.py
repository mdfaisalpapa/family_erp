import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

SERVICE_ITEMS = {
	"Monthly Rent": "Monthly Rent Charges",
	"Electricity Charges": "Electricity (EB) Utility Charges",
	"Water Charges": "Water & Sewerage Charges",
	"Other Property Charges": "Other Property Miscellaneous Charges",
}


def ensure_service_item(item_code, item_name):
	if not frappe.db.exists("Item", item_code):
		item_group = "Services"
		if not frappe.db.exists("Item Group", item_group):
			item_group = (
				frappe.db.get_value("Item Group", {"is_group": 0}, "name")
				or frappe.db.get_value("Item Group", {"parent_item_group": ("in", ("", None))}, "name")
				or "All Item Groups"
			)
		item = frappe.new_doc("Item")
		item.item_code = item_code
		item.item_name = item_name
		item.item_group = item_group
		item.stock_uom = "Nos"
		item.is_stock_item = 0
		item.include_item_in_manufacturing = 0
		item.flags.ignore_permissions = True
		item.flags.ignore_mandatory = True
		item.insert()
	elif not frappe.db.get_value("Item", item_code, "stock_uom"):
		frappe.db.set_value("Item", item_code, "stock_uom", "Nos")
	return item_code


def ensure_selling_price_list(currency="INR"):
	pl = (
		frappe.db.get_value("Price List", {"selling": 1, "enabled": 1}, "name")
		or frappe.db.get_single_value("Selling Settings", "selling_price_list")
	)
	if pl and frappe.db.exists("Price List", pl):
		return pl
	name = "Standard Selling"
	if not frappe.db.exists("Price List", name):
		doc = frappe.new_doc("Price List")
		doc.price_list_name = name
		doc.enabled = 1
		doc.selling = 1
		doc.currency = currency or "INR"
		doc.flags.ignore_permissions = True
		doc.insert()
	return name


class TenantMonthlyBill(Document):
	def validate(self):
		if self.lease_agreement and self.billing_month:
			dup = frappe.db.get_value(
				"Tenant Monthly Bill",
				{
					"lease_agreement": self.lease_agreement,
					"billing_month": self.billing_month,
					"docstatus": ["!=", 2],
					"name": ["!=", self.name or ""],
				},
				"name",
			)
			if dup:
				frappe.throw(
					_("A bill ({0}) already exists for lease {1} in {2}.").format(
						dup, self.lease_agreement, self.billing_month
					)
				)
		self.calculate_charges()

	def calculate_charges(self):
		if (self.eb_curr_reading is not None and flt(self.eb_curr_reading) > 0 and self.eb_prev_reading is None) or (
			self.eb_prev_reading is not None and flt(self.eb_prev_reading) > 0 and self.eb_curr_reading is None
		):
			frappe.throw(_("Provide both Previous and Current EB readings, or leave both empty."))
		if self.eb_curr_reading is not None and self.eb_prev_reading is not None:
			diff = flt(self.eb_curr_reading) - flt(self.eb_prev_reading)
			if diff < 0:
				frappe.throw(
					_("Current EB reading ({0}) cannot be less than previous EB reading ({1}).").format(
						self.eb_curr_reading, self.eb_prev_reading
					)
				)
			self.eb_units = diff
		else:
			self.eb_units = 0.0

		for fieldname, label in (
			("rent_amount", "Rent Amount"),
			("eb_amount", "EB Amount"),
			("eb_rate", "EB Rate Per Unit"),
			("eb_prev_reading", "EB Previous Reading"),
			("eb_curr_reading", "EB Current Reading"),
			("water_amount", "Water Amount"),
			("other_charges", "Other Charges"),
		):
			if flt(self.get(fieldname)) < 0:
				frappe.throw(_("{0} cannot be negative.").format(label))

		has_readings = flt(self.eb_curr_reading) > 0 or flt(self.eb_prev_reading) > 0
		inputs_changed = (
			self.is_new()
			or self.has_value_changed("eb_curr_reading")
			or self.has_value_changed("eb_prev_reading")
			or self.has_value_changed("eb_rate")
		)
		if flt(self.eb_units) > 0 and flt(self.eb_rate) > 0 and (not flt(self.eb_amount) or inputs_changed):
			self.eb_amount = flt(flt(self.eb_units) * flt(self.eb_rate), 2)
		elif has_readings and flt(self.eb_units) == 0 and (inputs_changed or not self.eb_amount):
			# Sub-meter readings were supplied with zero consumption
			self.eb_amount = 0.0
		elif not self.eb_amount:
			self.eb_amount = 0.0

		self.total_amount = flt(
			flt(self.rent_amount)
			+ flt(self.eb_amount)
			+ flt(self.water_amount)
			+ flt(self.other_charges),
			2,
		)

	def on_submit(self):
		bill_lines = [
			("Monthly Rent", flt(self.rent_amount), f"Monthly Rent for {self.billing_month}"),
			("Electricity Charges", flt(self.eb_amount), f"EB Units: {self.eb_units} @ {self.eb_rate}/unit"),
			("Water Charges", flt(self.water_amount), "Water Charges"),
			("Other Property Charges", flt(self.other_charges), self.other_charges_note or "Other Charges"),
		]
		positive_lines = [row for row in bill_lines if row[1] > 0]
		if not positive_lines:
			frappe.throw(_("At least one positive charge line is required to submit a Tenant Monthly Bill."))

		prev_ignore_perms = frappe.flags.ignore_permissions
		try:
			frappe.flags.ignore_permissions = True
			for code, name in SERVICE_ITEMS.items():
				ensure_service_item(code, name)

			cost_center = frappe.db.get_value("Property", self.property, "cost_center")
			company_currency = frappe.get_cached_value("Company", self.owner_company, "default_currency") or "INR"
			debit_to = frappe.get_cached_value("Company", self.owner_company, "default_receivable_account")
			income_account = frappe.get_cached_value("Company", self.owner_company, "default_income_account")
			selling_price_list = ensure_selling_price_list(company_currency)
			si = frappe.new_doc("Sales Invoice")
			si.company = self.owner_company
			si.customer = self.tenant
			si.posting_date = self.posting_date
			si.currency = company_currency
			si.conversion_rate = 1.0
			si.selling_price_list = selling_price_list
			si.price_list_currency = company_currency
			si.plc_conversion_rate = 1.0
			if debit_to:
				si.debit_to = debit_to
			si.remarks = f"{self.name}: Rent & Utilities bill for {self.billing_month} ({self.property})"

			for item_code, rate, desc in positive_lines:
				item_row = {
					"item_code": item_code,
					"qty": 1,
					"uom": "Nos",
					"stock_uom": "Nos",
					"conversion_factor": 1.0,
					"rate": rate,
					"description": desc,
					"cost_center": cost_center,
				}
				if income_account:
					item_row["income_account"] = income_account
				si.append("items", item_row)

			si.flags.ignore_permissions = True
			si.insert()
			si.submit()
		finally:
			frappe.flags.ignore_permissions = prev_ignore_perms

		self.db_set("sales_invoice", si.name)

	def on_cancel(self):
		self.ignore_linked_doctypes = ("Sales Invoice",)
		if self.sales_invoice and frappe.db.exists("Sales Invoice", self.sales_invoice):
			prev_ignore_perms = frappe.flags.ignore_permissions
			try:
				frappe.flags.ignore_permissions = True
				si_doc = frappe.get_doc("Sales Invoice", self.sales_invoice)
				if si_doc.docstatus == 1:
					si_doc.flags.ignore_permissions = True
					si_doc.cancel()
			finally:
				frappe.flags.ignore_permissions = prev_ignore_perms
