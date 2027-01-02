# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import re
import secrets

import frappe
from frappe import _
from frappe.model.document import Document


def _slugify(val):
	s = re.sub(r"[^a-z0-9]+", "-", str(val or "").strip().lower()).strip("-")
	return s[:48] or f"group-{secrets.token_hex(3)}"


class FamilyGroup(Document):
	def validate(self):
		if not self.slug:
			self.slug = _slugify(self.group_name)
		else:
			self.slug = _slugify(self.slug)

		if not self.invite_code:
			self.invite_code = secrets.token_urlsafe(12)

		seen_companies = set()
		for m in self.company_mappings or []:
			if not m.family_company:
				continue
			if m.family_company == self.primary_company:
				frappe.throw(_("Primary Company cannot be mapped to itself in Company Mappings."))
			if m.family_company in seen_companies:
				frappe.throw(_("Duplicate Family Company mapping: {0}").format(m.family_company))
			seen_companies.add(m.family_company)

		# Enforce 1:1 mapping: each authorised forwarder email belongs to exactly one company
		seen_forwarders = {}
		for fwd in self.statement_forwarders or []:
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
			if frappe.db.table_exists("Family Group"):
				conflicts = frappe.db.sql(
					"""SELECT sf.company, fg.name
					   FROM `tabStatement Forwarder` sf
					   INNER JOIN `tabFamily Group` fg
					     ON sf.parent = fg.name AND sf.parenttype = 'Family Group'
					   WHERE fg.is_active = 1
					     AND fg.name != %s
					     AND LOWER(TRIM(sf.email)) = %s
					     AND sf.company != %s
					   LIMIT 1""",
					(self.name or "", clean_email, clean_comp),
					as_dict=True,
				)
				if conflicts:
					frappe.throw(
						_("Forwarder email '{0}' is already linked to company '{1}' in Family Group '{2}'.").format(
							clean_email, conflicts[0].company, conflicts[0].name
						)
					)

		# Ensure head_user is listed in members table as Head and demote any former Head rows
		if self.head_user and self.primary_company:
			for mb in self.members or []:
				if mb.role == "Head" and mb.user != self.head_user:
					mb.role = "Member Editor"
			has_head = any(
				(mb.user == self.head_user and mb.company == self.primary_company and mb.role == "Head" and mb.status == "Active")
				for mb in (self.members or [])
			)
			if not has_head:
				existing = next(
					(mb for mb in (self.members or []) if mb.user == self.head_user and mb.company == self.primary_company),
					None,
				)
				if existing:
					existing.role = "Head"
					existing.status = "Active"
					existing.can_head_manage = 1
				else:
					self.append(
						"members",
						{
							"user": self.head_user,
							"company": self.primary_company,
							"display_name": frappe.db.get_value("User", self.head_user, "full_name") or self.head_user,
							"role": "Head",
							"status": "Active",
							"can_head_manage": 1,
							"joined_on": frappe.utils.today(),
						},
					)
