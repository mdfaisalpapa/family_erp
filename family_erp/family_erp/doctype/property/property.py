import frappe
from frappe import _
from frappe.model.document import Document


class Property(Document):
	def before_save(self):
		self.ensure_cost_center()
		self.sync_eb_consumer_no()

	def sync_eb_consumer_no(self):
		eb_rows = self.get("eb_services") or []
		if not eb_rows:
			return
		active_nos = [r.service_no for r in eb_rows if r.service_no and r.is_active]
		self.eb_consumer_no = ", ".join(active_nos) if active_nos else ""

	def ensure_cost_center(self):
		if self.cost_center:
			if self.owner_company:
				cc_company = frappe.db.get_value("Cost Center", self.cost_center, "company")
				if cc_company and cc_company != self.owner_company:
					frappe.throw(
						frappe._("Cost Center {0} belongs to {1}, not {2}.").format(
							self.cost_center, cc_company, self.owner_company
						)
					)
			return
		if not self.owner_company:
			return

		abbr = frappe.get_cached_value("Company", self.owner_company, "abbr")
		root_cost_center = frappe.db.get_value(
			"Cost Center",
			{"company": self.owner_company, "is_group": 1, "parent_cost_center": ("in", ("", None))},
			"name",
		)
		if not root_cost_center:
			root_cost_center = frappe.db.get_value(
				"Cost Center",
				{"company": self.owner_company, "is_group": 1},
				"name",
			)

		cc_name = f"{self.property_name} - {abbr}"
		if not frappe.db.exists("Cost Center", cc_name):
			cc = frappe.new_doc("Cost Center")
			cc.cost_center_name = self.property_name
			cc.company = self.owner_company
			cc.parent_cost_center = root_cost_center
			cc.is_group = 0
			cc.flags.ignore_permissions = True
			cc.insert()
			self.cost_center = cc.name
		else:
			if frappe.db.get_value("Cost Center", cc_name, "is_group"):
				frappe.throw(
					frappe._("Cost Center {0} is a group and cannot be assigned to a Property.").format(cc_name)
				)
			self.cost_center = cc_name
