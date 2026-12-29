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
		if fg:
			candidate = f"{fg}::{title}"
			self.name = candidate if not frappe.db.exists("Family Rule Group", candidate) else title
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
