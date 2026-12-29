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

		# Ensure head_user is listed in members table as Head and demote any former Head rows
		if self.head_user and self.primary_company:
			for mb in self.members or []:
				if mb.role == "Head" and mb.user != self.head_user:
					mb.role = "Member"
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
