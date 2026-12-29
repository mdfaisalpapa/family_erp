# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Whitelisted APIs for managing & previewing JSON bank/CC parser templates."""

import io
import json
from types import SimpleNamespace

import frappe
from frappe import _

from family_erp.api.portal_common import resolve_portal_company
from family_erp.tasks.parsers.engine import (
	extract_cc_meta_from_config,
	extract_rows_with_config,
	list_parser_configs,
	load_parser_config,
	validate_parser_config,
)
from family_erp.utils.family_group import get_family_group_for_company, is_group_head


def _require_template_editor(family_group=None):
	"""Allow System Manager (global or any group) or Group Head (strictly their own group)."""
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Authentication required."), frappe.PermissionError)
	if user == "Administrator" or "System Manager" in set(frappe.get_roles(user)):
		return True, family_group
	company, _cw = resolve_portal_company()
	fg = get_family_group_for_company(company)
	if not fg or not is_group_head(user, fg):
		frappe.throw(_("Only System Managers or a Family Group Head can manage parser templates."), frappe.PermissionError)
	if family_group and family_group != fg.name:
		frappe.throw(_("You can only manage parser templates for your own Family Group."), frappe.PermissionError)
	return False, fg.name


@frappe.whitelist()
def list_parser_templates():
	"""List built-in JSON parser configs plus visible custom `Statement Parser Template` docs."""
	company, _cw = resolve_portal_company()
	fg = get_family_group_for_company(company)
	fg_name = fg.name if fg else None

	templates = []
	seen_keys = set()

	# Custom DB templates (tenant-private & global)
	if frappe.db.table_exists("Statement Parser Template"):
		rows = frappe.get_all(
			"Statement Parser Template",
			fields=["name", "template_key", "label", "family_group", "mode", "is_active", "config_json", "description"],
			order_by="template_key asc",
		)
		is_sm = "System Manager" in set(frappe.get_roles(frappe.session.user))
		for r in rows:
			if r.family_group and not is_sm and r.family_group != fg_name:
				continue
			seen_keys.add(r.template_key)
			templates.append(
				{
					"name": r.name,
					"key": r.template_key,
					"label": r.label,
					"mode": r.mode,
					"family_group": r.family_group or "",
					"is_active": int(r.is_active or 0),
					"source": "custom",
					"description": r.description or "",
					"config_json": r.config_json or "",
				}
			)

	# Built-in JSON configs shipped with the app
	for key in list_parser_configs():
		if key in seen_keys:
			continue
		cfg = load_parser_config(key)
		templates.append(
			{
				"name": key,
				"key": key,
				"label": cfg.get("label") or key,
				"mode": cfg.get("mode") or "line_regex",
				"family_group": "",
				"is_active": 1,
				"source": "builtin",
				"description": "Built-in JSON parser config",
				"config_json": json.dumps(cfg, indent=2),
			}
		)

	templates.sort(key=lambda x: (0 if x["source"] == "custom" else 1, x["key"]))
	return {"ok": True, "templates": templates}


@frappe.whitelist(methods=["POST"])
def save_parser_template(template_data):
	"""Create or update a custom `Statement Parser Template` with strict JSON & ReDoS validation."""
	data = frappe.parse_json(template_data) if isinstance(template_data, str) else (template_data or {})
	if not isinstance(data, dict):
		frappe.throw(_("Invalid template payload."))

	is_sm, target_group = _require_template_editor((data.get("family_group") or "").strip() or None)
	key = str(data.get("template_key") or data.get("key") or "").strip().lower()
	label = str(data.get("label") or "").strip()
	raw_cfg = data.get("config_json")
	if isinstance(raw_cfg, dict):
		raw_cfg = json.dumps(raw_cfg, indent=2)
	ok, errors = validate_parser_config(raw_cfg)
	if not ok:
		frappe.throw(_("Invalid parser config: {0}").format("; ".join(errors)))

	cfg_obj = json.loads(raw_cfg)
	mode = cfg_obj.get("mode") or data.get("mode") or "line_regex"

	if frappe.db.exists("Statement Parser Template", key):
		doc = frappe.get_doc("Statement Parser Template", key)
		if not is_sm and doc.family_group != target_group:
			frappe.throw(_("Cannot overwrite a global or another group's parser template."), frappe.PermissionError)
	else:
		doc = frappe.new_doc("Statement Parser Template")
		doc.template_key = key

	doc.label = label or cfg_obj.get("label") or key
	doc.family_group = target_group
	doc.mode = mode
	doc.is_active = 1 if int(data.get("is_active", 1)) else 0
	doc.description = str(data.get("description") or "").strip()
	doc.config_json = json.dumps(cfg_obj, indent=2)
	doc.flags.ignore_permissions = True
	doc.save() if not doc.is_new() else doc.insert()
	return {"ok": True, "name": doc.name, "key": doc.template_key, "mode": doc.mode, "family_group": doc.family_group or ""}


@frappe.whitelist(methods=["POST"])
def delete_parser_template(name):
	"""Delete a custom `Statement Parser Template` (never touches built-in JSON files)."""
	clean = str(name or "").strip().lower()
	if not clean or not frappe.db.exists("Statement Parser Template", clean):
		frappe.throw(_("Custom parser template '{0}' not found.").format(clean), frappe.DoesNotExistError)
	doc = frappe.get_doc("Statement Parser Template", clean)
	is_sm, target_group = _require_template_editor(doc.family_group or None)
	if not is_sm and doc.family_group != target_group:
		frappe.throw(_("Cannot delete a global or another group's parser template."), frappe.PermissionError)
	frappe.delete_doc("Statement Parser Template", doc.name, ignore_permissions=True)
	return {"ok": True, "deleted": doc.name}


@frappe.whitelist(methods=["POST"])
def test_parser_config(config_json, sample_text="", file_url="", password=""):
	"""Dry-run a JSON parser config against pasted text or an uploaded sample PDF."""
	_require_template_editor()
	ok, errors = validate_parser_config(config_json)
	if not ok:
		return {"ok": False, "errors": errors, "rows": [], "count": 0}
	cfg = frappe.parse_json(config_json) if isinstance(config_json, str) else config_json

	pages_text = []
	if file_url:
		import pdfplumber
		from family_erp.tasks.email_statements import _resolve_file_bytes

		raw_bytes, _fname = _resolve_file_bytes(file_url)
		with pdfplumber.open(io.BytesIO(raw_bytes), password=(password or None)) as pdf:
			pages_text = [(p.extract_text() or "") for p in pdf.pages]
	elif sample_text:
		pages_text = str(sample_text).split("\f")
	else:
		frappe.throw(_("Provide either sample_text or file_url to test the parser config."))

	dummy_rule = SimpleNamespace(
		date_format="auto",
		debit_tx_type="Expense",
		credit_tx_type="Income",
		section_filter="All",
		target_account="",
		company="",
		name="preview",
	)
	meta = {}
	rows = extract_rows_with_config(pages_text, dummy_rule, {}, cfg, meta=meta)
	cc_meta = extract_cc_meta_from_config(pages_text)
	return {
		"ok": True,
		"count": len(rows),
		"rows": rows[:100],
		"detected_suffixes": meta.get("detected_suffixes") or [],
		"cc_meta": cc_meta,
		"pages": len(pages_text),
	}
