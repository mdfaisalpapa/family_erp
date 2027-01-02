# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from family_erp.utils.rules_engine import clear_rules_cache


class FamilyRuleGroup(Document):
	def autoname(self):
		title = (self.title or "").strip()
		fg = (self.family_group or "").strip()
		if not fg:
			from family_erp.utils.family_group import get_user_allowed_family_groups
			allowed = get_user_allowed_family_groups(frappe.session.user)
			if isinstance(allowed, list) and len(allowed) == 1:
				fg = allowed[0]
				self.family_group = fg
		if fg:
			self.name = f"{fg}::{title}"
		else:
			self.name = title

	def validate(self):
		self.title = (self.title or "").strip()
		if not self.title:
			frappe.throw(_("Rule Group title is required."))
		my_fg = (self.family_group or "").strip()
		existing = frappe.get_all(
			"Family Rule Group",
			filters={"title": self.title, "name": ["!=", self.name or ""]},
			fields=["name", "family_group"],
			ignore_permissions=True,
		)
		for row in existing:
			if (row.get("family_group") or "").strip() == my_fg:
				frappe.throw(_("A Rule Group titled '{0}' already exists in this Family Group.").format(self.title))

	def on_update(self):
		old = self.get_doc_before_save()
		if old and (old.family_group or None) != (self.family_group or None):
			clear_rules_cache(family_group=old.family_group or None)
		clear_rules_cache(family_group=self.family_group or None)

	def on_trash(self):
		clear_rules_cache(family_group=self.family_group or None)
