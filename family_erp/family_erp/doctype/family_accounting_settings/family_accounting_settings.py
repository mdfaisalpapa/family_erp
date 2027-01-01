import frappe
from frappe import _
from frappe.model.document import Document


class FamilyAccountingSettings(Document):
	def validate(self):
		# Enforce 1:1 mapping: each authorised forwarder email belongs to exactly one company
		seen_forwarders = {}
		for fwd in self.get("statement_forwarders") or []:
			clean_email = (fwd.email or "").strip().lower()
			clean_comp = (fwd.company or "").strip()
			if not clean_email or not clean_comp:
				continue
			fwd.email = clean_email
			if clean_email in seen_forwarders and seen_forwarders[clean_email] != clean_comp:
				frappe.throw(
					_("Forwarder email '{0}' is already linked to company '{1}'. Each forwarder email can only map to one company.").format(
						clean_email, seen_forwarders[clean_email]
					)
				)
			seen_forwarders[clean_email] = clean_comp

	def get_mapping(self, family_company):
		"""Return matching Family Company Mapping row for family_company or throw ValidationError."""
		if not family_company:
			frappe.throw(_("Family Company is required to fetch accounting mapping."))

		for mapping in self.company_mappings:
			if mapping.family_company == family_company:
				return mapping

		frappe.throw(
			_("No Family Company Mapping found in Family Accounting Settings for company '{0}'.").format(
				family_company
			),
			title=_("Mapping Missing"),
		)
