# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import json
import re

import frappe
from frappe import _
from frappe.model.document import Document

from family_erp.tasks.parsers.engine import clear_parser_config_cache, validate_parser_config

_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_]{1,62}$")


class StatementParserTemplate(Document):
	def autoname(self):
		key = (self.template_key or "").strip().lower()
		scope = (self.family_group or "").strip() or "global"
		self.name = f"{scope}::{key}"

	def validate(self):
		self.template_key = (self.template_key or "").strip().lower()
		if not _KEY_RE.match(self.template_key):
			frappe.throw(
				_("Template Key must be 2–63 lowercase letters, numbers, or underscores.")
			)
		# Enforce uniqueness per (family_group, template_key) instead of globally
		dup_filters = {"template_key": self.template_key, "name": ["!=", self.name or ""]}
		existing = frappe.get_all(
			"Statement Parser Template",
			filters=dup_filters,
			fields=["name", "family_group"],
			ignore_permissions=True,
		)
		my_fg = (self.family_group or "").strip()
		for row in existing:
			row_fg = (row.get("family_group") or "").strip()
			if row_fg == my_fg:
				scope_lbl = my_fg or "global"
				frappe.throw(
					_("A parser template with key '{0}' already exists for scope '{1}'.").format(
						self.template_key, scope_lbl
					)
				)
		try:
			cfg = json.loads(self.config_json or "")
		except Exception as exc:
			frappe.throw(_("Invalid JSON in Config JSON: {0}").format(exc))
		if not isinstance(cfg, dict):
			frappe.throw(_("Config JSON must be a JSON object."))
		cfg["key"] = self.template_key
		if not cfg.get("label") and self.label:
			cfg["label"] = self.label
		if not cfg.get("mode") and self.mode:
			cfg["mode"] = self.mode
		ok, errors = validate_parser_config(cfg, allow_post_hook=False)
		if not ok:
			frappe.throw(_("Invalid parser config: {0}").format("; ".join(errors)))
		self.mode = cfg.get("mode") or self.mode or "line_regex"
		self.config_json = json.dumps(cfg, indent=2)

	def on_update(self):
		clear_parser_config_cache(self.template_key)

	def on_trash(self):
		clear_parser_config_cache(self.template_key)
