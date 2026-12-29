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


def _is_sm(user=None):
	u = user or frappe.session.user
	if not u or u == "Guest":
		return False
	return u == "Administrator" or "System Manager" in set(frappe.get_roles(u))


def _require_template_editor(family_group=None):
	"""Allow System Manager (global or any group) or Group Head (strictly their own group)."""
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Authentication required."), frappe.PermissionError)
	if _is_sm(user):
		return True, family_group
	company, _cw = resolve_portal_company()
	fg = get_family_group_for_company(company)
	if not fg or not is_group_head(user, fg):
		frappe.throw(_("Only System Managers or a Family Group Head can manage parser templates."), frappe.PermissionError)
	if family_group and family_group != fg.name:
		frappe.throw(_("You can only manage parser templates for your own Family Group."), frappe.PermissionError)
	return False, fg.name


def _find_existing_template_doc(name=None, key=None, family_group=None):
	"""Lookup a `Statement Parser Template` by exact doc name, or by `(template_key, family_group)`."""
	if name and frappe.db.exists("Statement Parser Template", name):
		return frappe.get_doc("Statement Parser Template", name)
	if not key:
		return None
	target_fg = (family_group or "").strip()
	# Exact composite name match
	comp_name = f"{target_fg or 'global'}::{key}"
	if frappe.db.exists("Statement Parser Template", comp_name):
		return frappe.get_doc("Statement Parser Template", comp_name)
	# Legacy single-field autoname or matching row by (template_key, family_group)
	rows = frappe.get_all(
		"Statement Parser Template",
		filters={"template_key": key},
		fields=["name", "family_group"],
		ignore_permissions=True,
	)
	for r in rows:
		if (r.get("family_group") or "").strip() == target_fg:
			return frappe.get_doc("Statement Parser Template", r["name"])
	return None


def _authorize_preview_file(file_url, is_sm, target_group):
	"""Verify caller has read access to `file_url` and it is a PDF inside their scope."""
	clean_url = str(file_url or "").strip()
	if not clean_url:
		frappe.throw(_("Invalid file_url."))
	if not frappe.db.exists("File", {"file_url": clean_url}):
		frappe.throw(_("File not found."), frappe.DoesNotExistError)
	fdoc = frappe.get_doc("File", {"file_url": clean_url})
	fname = (fdoc.file_name or clean_url).lower()
	if not fname.endswith(".pdf"):
		frappe.throw(_("Only PDF files are supported for parser previews."))
	user = frappe.session.user
	if not is_sm:
		# Must be readable by the current user via Frappe permissions (or owned by them)
		if fdoc.owner != user and not frappe.has_permission("File", ptype="read", doc=fdoc, user=user):
			frappe.throw(_("You do not have permission to read this file."), frappe.PermissionError)
		# If attached to a tenant-scoped document, verify its group matches the caller's group
		if fdoc.attached_to_doctype and fdoc.attached_to_name:
			att_dt = fdoc.attached_to_doctype
			if att_dt in ("Email Statement Log", "Statement Email Rule") and frappe.db.exists(att_dt, fdoc.attached_to_name):
				att_fg = frappe.db.get_value(att_dt, fdoc.attached_to_name, "family_group")
				if not target_group or att_fg != target_group:
					frappe.throw(_("You do not have permission to read this file."), frappe.PermissionError)
			elif fdoc.owner != user:
				# Reject files attached to unrelated doctypes owned by other users
				frappe.throw(_("You do not have permission to preview this file."), frappe.PermissionError)
	content = fdoc.get_content()
	if isinstance(content, str):
		return content.encode("utf-8"), fdoc.file_name or clean_url
	return bytes(content), fdoc.file_name or clean_url


@frappe.whitelist()
def list_parser_templates():
	"""List built-in JSON parser configs plus visible custom `Statement Parser Template` docs."""
	company, _cw = resolve_portal_company()
	fg = get_family_group_for_company(company)
	fg_name = fg.name if fg else None
	is_sm = _is_sm()
	can_head_edit = bool(fg and is_group_head(frappe.session.user, fg))

	templates = []
	seen_keys = set()

	# Custom DB templates (tenant-private & global)
	if frappe.db.table_exists("Statement Parser Template"):
		rows = frappe.get_all(
			"Statement Parser Template",
			fields=["name", "template_key", "label", "family_group", "mode", "is_active", "config_json", "description"],
			order_by="template_key asc, family_group desc",
			ignore_permissions=True,
		)
		for r in rows:
			r_fg = (r.family_group or "").strip()
			if r_fg and not is_sm and r_fg != fg_name:
				continue
			seen_keys.add(r.template_key)
			can_edit = is_sm or (can_head_edit and bool(r_fg) and r_fg == fg_name)
			templates.append(
				{
					"name": r.name,
					"key": r.template_key,
					"label": r.label,
					"mode": r.mode,
					"family_group": r_fg,
					"is_active": int(r.is_active or 0),
					"source": "custom",
					"can_edit": can_edit,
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
				"can_edit": False,
				"description": "Built-in JSON parser config",
				"config_json": json.dumps(cfg, indent=2),
			}
		)

	templates.sort(key=lambda x: (0 if x["source"] == "custom" else 1, x["key"], x["family_group"]))
	return {"ok": True, "templates": templates}


@frappe.whitelist(methods=["POST"])
def save_parser_template(template_data):
	"""Create or update a custom `Statement Parser Template` with strict JSON & ReDoS validation."""
	data = frappe.parse_json(template_data) if isinstance(template_data, str) else (template_data or {})
	if not isinstance(data, dict):
		frappe.throw(_("Invalid template payload."))

	is_sm, target_group = _require_template_editor((data.get("family_group") or "").strip() or None)
	doc_name = str(data.get("name") or "").strip()
	key = str(data.get("template_key") or data.get("key") or "").strip().lower()
	label = str(data.get("label") or "").strip()
	raw_cfg = data.get("config_json")
	if isinstance(raw_cfg, dict):
		raw_cfg = json.dumps(raw_cfg, indent=2)
	ok, errors = validate_parser_config(raw_cfg, allow_post_hook=False)
	if not ok:
		frappe.throw(_("Invalid parser config: {0}").format("; ".join(errors)))

	cfg_obj = json.loads(raw_cfg)
	mode = cfg_obj.get("mode") or data.get("mode") or "line_regex"

	doc = _find_existing_template_doc(name=doc_name or None, key=key, family_group=target_group)
	if doc:
		if not is_sm and (doc.family_group or "").strip() != (target_group or ""):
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
	clean = str(name or "").strip()
	if not clean:
		frappe.throw(_("Template name is required."))
	is_sm, caller_group = _require_template_editor()
	doc = _find_existing_template_doc(name=clean, key=clean.lower(), family_group=caller_group)
	if not doc:
		frappe.throw(_("Custom parser template '{0}' not found.").format(clean), frappe.DoesNotExistError)
	if not is_sm and (doc.family_group or "").strip() != (caller_group or ""):
		frappe.throw(_("Cannot delete a global or another group's parser template."), frappe.PermissionError)
	frappe.delete_doc("Statement Parser Template", doc.name, ignore_permissions=True)
	return {"ok": True, "deleted": doc.name}


@frappe.whitelist(methods=["POST"])
def test_parser_config(config_json, sample_text="", file_url="", password=""):
	"""Dry-run a JSON parser config against pasted text or an authorized sample PDF."""
	is_sm, target_group = _require_template_editor()
	ok, errors = validate_parser_config(config_json, allow_post_hook=False)
	if not ok:
		return {"ok": False, "errors": errors, "rows": [], "count": 0}
	cfg = frappe.parse_json(config_json) if isinstance(config_json, str) else config_json

	pages_text = []
	if file_url:
		import pdfplumber

		raw_bytes, _fname = _authorize_preview_file(file_url, is_sm=is_sm, target_group=target_group)
		if len(raw_bytes or b"") > 20 * 1024 * 1024:
			frappe.throw(_("PDF exceeds maximum preview size (20 MB)."))
		with pdfplumber.open(io.BytesIO(raw_bytes), password=(password or None)) as pdf:
			if len(pdf.pages) > 100:
				frappe.throw(_("PDF exceeds maximum preview page count (100 pages)."))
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
	rows = extract_rows_with_config(pages_text, dummy_rule, {}, cfg, meta=meta, allow_post_hook=False)
	cc_meta = extract_cc_meta_from_config(pages_text)
	return {
		"ok": True,
		"count": len(rows),
		"rows": rows[:100],
		"detected_suffixes": meta.get("detected_suffixes") or [],
		"cc_meta": cc_meta,
		"pages": len(pages_text),
	}
