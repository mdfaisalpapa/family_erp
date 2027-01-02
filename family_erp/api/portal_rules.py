# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Global Automation Rules & Rule Group portal endpoints (System Manager only)."""

import frappe
from frappe import _
from frappe.desk.doctype.tag.tag import DocTags
from frappe.utils import cint, flt, today

from family_erp.api.portal_common import parse_json_dict as _parse_json_dict
from family_erp.api.portal_common import require_rules_manager


def _normalize_trigger_dict(t):
	"""Normalize trigger dict, handling invert -> negated and safely converting trigger_value."""
	raw_val = t.get("trigger_value")
	return {
		"trigger_type": (t.get("trigger_type") or "").strip(),
		"trigger_value": "" if raw_val is None else str(raw_val),
		"negated": 1 if cint(t.get("negated") if t.get("negated") is not None else t.get("invert")) else 0,
	}
from family_erp.utils.rules_engine import (
	clear_rules_cache,
	compute_all_rule_conflicts,
	evaluate_rules,
	find_mergeable_rules,
	find_rule_conflicts,
	serialize_rule_doc,
)


def _caller_family_group(company=None):
	from family_erp.utils.family_group import get_family_group_for_company

	comp = company or require_rules_manager()
	fg = get_family_group_for_company(comp)
	return fg.name if fg else None


def _assert_doc_in_group(doc, family_group, label="Record"):
	doc_group = (getattr(doc, "family_group", None) or "").strip() or None
	req_group = (family_group or "").strip() or None
	if doc_group != req_group:
		frappe.throw(_("You do not have permission to access this {0}.").format(label), frappe.PermissionError)


def _load_all_serialized_rules(family_group=None):
	filters = {"family_group": family_group} if family_group else {"family_group": ["in", ["", None]]}
	rules = frappe.get_all(
		"Family Automation Rule",
		filters=filters,
		fields=["name", "title", "rule_group", "sort_order", "is_active", "match_all", "stop_processing"],
	)
	rule_names = [r.name for r in rules]
	trig_by_rule = {}
	act_by_rule = {}
	if rule_names:
		for t in frappe.get_all(
			"Family Rule Trigger",
			filters={"parenttype": "Family Automation Rule", "parent": ["in", rule_names]},
			fields=["parent", "trigger_type", "trigger_value", "negated"],
			order_by="idx asc",
		):
			trig_by_rule.setdefault(t.parent, []).append(
				{
					"trigger_type": t.trigger_type or "",
					"trigger_value": t.trigger_value or "",
					"negated": cint(t.negated),
				}
			)
		for a in frappe.get_all(
			"Family Rule Action",
			filters={"parenttype": "Family Automation Rule", "parent": ["in", rule_names]},
			fields=["parent", "action_type", "action_value"],
			order_by="idx asc",
		):
			act_by_rule.setdefault(a.parent, []).append(
				{
					"action_type": a.action_type or "",
					"action_value": a.action_value or "",
				}
			)
	return [
		{
			"name": r.name,
			"title": r.title or "",
			"rule_group": r.rule_group or "",
			"sort_order": cint(r.sort_order),
			"is_active": cint(r.is_active),
			"match_all": cint(r.match_all),
			"stop_processing": cint(r.stop_processing),
			"triggers": trig_by_rule.get(r.name, []),
			"actions": act_by_rule.get(r.name, []),
		}
		for r in rules
	]


def _doctype_select_options(doctype, fieldname):
	meta = frappe.get_meta(doctype)
	df = meta.get_field(fieldname)
	if not df or not df.options:
		return set()
	return {opt.strip() for opt in df.options.split("\n") if opt.strip()}


@frappe.whitelist()
def get_automation_rules():
	"""
	Returns all Family Rule Groups (ordered by sort_order ASC, title ASC) with their nested
	Family Automation Rules (ordered by sort_order ASC, title ASC), triggers, and actions.
	"""
	company = require_rules_manager()
	fg_name = _caller_family_group(company)
	group_filters = {"family_group": fg_name} if fg_name else {"family_group": ["in", ["", None]]}

	groups = frappe.get_all(
		"Family Rule Group",
		filters=group_filters,
		fields=["name", "title", "sort_order", "is_active", "description"],
		order_by="sort_order asc, title asc",
	)
	rules = frappe.get_all(
		"Family Automation Rule",
		filters=group_filters,
		fields=["name", "title", "rule_group", "sort_order", "is_active", "match_all", "stop_processing"],
		order_by="sort_order asc, title asc",
	)

	rule_names = [r.name for r in rules]
	trig_by_rule = {}
	act_by_rule = {}
	if rule_names:
		for t in frappe.get_all(
			"Family Rule Trigger",
			filters={"parenttype": "Family Automation Rule", "parent": ["in", rule_names]},
			fields=["parent", "trigger_type", "trigger_value", "negated"],
			order_by="idx asc",
		):
			trig_by_rule.setdefault(t.parent, []).append(
				{
					"trigger_type": t.trigger_type or "",
					"trigger_value": t.trigger_value or "",
					"negated": cint(t.negated),
				}
			)
		for a in frappe.get_all(
			"Family Rule Action",
			filters={"parenttype": "Family Automation Rule", "parent": ["in", rule_names]},
			fields=["parent", "action_type", "action_value"],
			order_by="idx asc",
		):
			act_by_rule.setdefault(a.parent, []).append(
				{
					"action_type": a.action_type or "",
					"action_value": a.action_value or "",
				}
			)

	serialized_rules = []
	rules_by_group = {}
	for r in rules:
		item = {
			"name": r.name,
			"title": r.title or "",
			"rule_group": r.rule_group or "",
			"sort_order": cint(r.sort_order),
			"is_active": cint(r.is_active),
			"match_all": cint(r.match_all),
			"stop_processing": cint(r.stop_processing),
			"triggers": trig_by_rule.get(r.name, []),
			"actions": act_by_rule.get(r.name, []),
		}
		serialized_rules.append(item)
		rules_by_group.setdefault(r.rule_group, []).append(item)

	conflicts_map = compute_all_rule_conflicts(serialized_rules)
	conflict_count = 0
	active_conflict_count = 0
	for item in serialized_rules:
		item_conflicts = conflicts_map.get(item["name"], [])
		item["conflicts"] = item_conflicts
		if item_conflicts:
			conflict_count += 1
			if item["is_active"] == 1 and any(c.get("is_active") == 1 for c in item_conflicts):
				active_conflict_count += 1

	groups_out = []
	for g in groups:
		grules = rules_by_group.get(g.name, [])
		groups_out.append(
			{
				"name": g.name,
				"title": g.title or g.name,
				"sort_order": cint(g.sort_order),
				"is_active": cint(g.is_active),
				"description": g.description or "",
				"active_count": sum(1 for r in grules if r["is_active"] == 1),
				"total_count": len(grules),
				"rules": grules,
			}
		)

	can_write = False
	try:
		require_rules_manager()
		can_write = True
	except Exception:
		can_write = False
	return {
		"groups": groups_out,
		"total_rules": len(rules),
		"active_rules": sum(1 for r in rules if cint(r.is_active) == 1),
		"conflict_count": conflict_count,
		"active_conflict_count": active_conflict_count,
		"can_write": can_write,
	}


@frappe.whitelist(methods=["POST"])
def check_automation_rule_conflicts(rule_data=None, exclude_name=None):
	"""Checks candidate rule_data against all existing Family Automation Rules for duplicates, conflicts, and mergeable rules."""
	company = require_rules_manager()
	fg_name = _caller_family_group(company)
	data = _parse_json_dict(rule_data)
	if isinstance(data.get("triggers"), list):
		data["triggers"] = [_normalize_trigger_dict(t) for t in data["triggers"] if isinstance(t, dict)]
	excl = (exclude_name or data.get("name") or "").strip() or None
	existing = _load_all_serialized_rules(family_group=fg_name)
	conflicts = find_rule_conflicts(data, existing, exclude_name=excl)
	conflict_names = {c.get("rule_name") for c in conflicts}
	suggestions = [
		s for s in find_mergeable_rules(data, existing, exclude_name=excl)
		if s.get("rule_name") not in conflict_names
	]
	return {"conflicts": conflicts, "suggestions": suggestions}


@frappe.whitelist(methods=["POST"])
def save_automation_rule(rule_data, allow_conflicts=0):
	"""Creates or updates a Family Automation Rule with validation and conflict detection."""
	company = require_rules_manager("You do not have write permission to modify automation rules.")
	fg_name = _caller_family_group(company)

	data = _parse_json_dict(rule_data)
	rule_name = (data.get("name") or data.get("rule_name") or "").strip()
	title = (data.get("title") or "").strip()
	rule_group = (data.get("rule_group") or "").strip()
	triggers = data.get("triggers") or []
	actions = data.get("actions") or []

	if not title:
		frappe.throw(_("Rule title is required."))
	if not rule_group or not frappe.db.exists("Family Rule Group", rule_group):
		frappe.throw(_("A valid Rule Group is required."))
	rg_group = frappe.db.get_value("Family Rule Group", rule_group, "family_group")
	if fg_name and rg_group != fg_name:
		frappe.throw(_("You do not have permission to add rules to that Rule Group."), frappe.PermissionError)
	if not triggers:
		frappe.throw(_("At least one trigger is required."))
	if not actions:
		frappe.throw(_("At least one action is required."))

	valid_triggers = _doctype_select_options("Family Rule Trigger", "trigger_type")
	valid_actions = _doctype_select_options("Family Rule Action", "action_type")

	clean_triggers = []
	for t in triggers:
		norm_t = _normalize_trigger_dict(t)
		t_type = norm_t["trigger_type"]
		if valid_triggers and t_type not in valid_triggers:
			frappe.throw(_("Invalid trigger type: {0}").format(t_type))
		clean_triggers.append(norm_t)

	clean_actions = []
	for a in actions:
		a_type = (a.get("action_type") or "").strip()
		if valid_actions and a_type not in valid_actions:
			frappe.throw(_("Invalid action type: {0}").format(a_type))
		clean_actions.append(
			{
				"action_type": a_type,
				"action_value": "" if a.get("action_value") is None else str(a.get("action_value")),
			}
		)

	candidate = {
		"name": rule_name or None,
		"title": title,
		"rule_group": rule_group,
		"match_all": cint(data.get("match_all", 1)),
		"stop_processing": cint(data.get("stop_processing", 0)),
		"is_active": cint(data.get("is_active", 1)),
		"triggers": clean_triggers,
		"actions": clean_actions,
	}

	existing = _load_all_serialized_rules(family_group=fg_name)
	conflicts = find_rule_conflicts(candidate, existing, exclude_name=rule_name or None)
	conflict_names = {c.get("rule_name") for c in conflicts}
	suggestions = []
	if not rule_name:
		suggestions = [
			s for s in find_mergeable_rules(candidate, existing, exclude_name=None)
			if s.get("rule_name") not in conflict_names
		]
	if (conflicts or suggestions) and not cint(allow_conflicts):
		msg_parts = []
		if conflicts:
			msg_parts.append(f"{len(conflicts)} potential duplicate or conflicting rule(s)")
		if suggestions:
			msg_parts.append(f"{len(suggestions)} existing rule(s) you can extend with '|'")
		return {
			"ok": False,
			"needs_confirmation": True,
			"conflicts": conflicts,
			"suggestions": suggestions,
			"message": _("Found {0}.").format(" and ".join(msg_parts)),
		}

	if rule_name:
		if not frappe.db.exists("Family Automation Rule", rule_name):
			frappe.throw(_("Family Automation Rule '{0}' does not exist.").format(rule_name), frappe.DoesNotExistError)
		doc = frappe.get_doc("Family Automation Rule", rule_name)
		_assert_doc_in_group(doc, fg_name, "automation rule")
	else:
		doc = frappe.new_doc("Family Automation Rule")

	doc.title = title
	doc.rule_group = rule_group
	if fg_name and hasattr(doc, "family_group"):
		doc.family_group = fg_name
	doc.sort_order = cint(data.get("sort_order", 10))
	doc.is_active = cint(data.get("is_active", 1))
	doc.match_all = cint(data.get("match_all", 1))
	doc.stop_processing = cint(data.get("stop_processing", 0))
	doc.set("triggers", clean_triggers)
	doc.set("actions", clean_actions)
	doc.flags.ignore_permissions = True
	doc.save() if rule_name else doc.insert()

	clear_rules_cache(family_group=fg_name)
	return {"ok": True, "rule_name": doc.name, "conflicts": conflicts}


@frappe.whitelist(methods=["POST"])
def delete_automation_rule(rule_name):
	"""Deletes a Family Automation Rule and clears the rules cache."""
	company = require_rules_manager("You do not have write permission to delete automation rules.")
	fg_name = _caller_family_group(company)
	if not rule_name or not frappe.db.exists("Family Automation Rule", rule_name):
		frappe.throw(_("Family Automation Rule '{0}' does not exist.").format(rule_name), frappe.DoesNotExistError)

	doc = frappe.get_doc("Family Automation Rule", rule_name)
	_assert_doc_in_group(doc, fg_name, "automation rule")
	frappe.delete_doc("Family Automation Rule", rule_name, ignore_permissions=True)
	clear_rules_cache(family_group=fg_name)
	return {"ok": True, "deleted": rule_name}


def _toggle_rule_doc(doctype, docname, is_active):
	company = require_rules_manager("You do not have write permission to modify automation rules.")
	fg_name = _caller_family_group(company)
	if not docname or not frappe.db.exists(doctype, docname):
		frappe.throw(_("{0} '{1}' does not exist.").format(doctype, docname), frappe.DoesNotExistError)

	doc = frappe.get_doc(doctype, docname)
	_assert_doc_in_group(doc, fg_name, doctype)
	doc.is_active = 1 if cint(is_active) else 0
	doc.flags.ignore_permissions = True
	doc.save()
	clear_rules_cache(family_group=fg_name)
	return {"ok": True, "name": doc.name, "is_active": cint(doc.is_active)}


@frappe.whitelist(methods=["POST"])
def toggle_automation_rule(rule_name, is_active):
	"""Enables or disables a Family Automation Rule and clears the rules cache."""
	return _toggle_rule_doc("Family Automation Rule", rule_name, is_active)


@frappe.whitelist(methods=["POST"])
def toggle_rule_group(group_name, is_active):
	"""Enables or disables a Family Rule Group and clears the rules cache."""
	return _toggle_rule_doc("Family Rule Group", group_name, is_active)


@frappe.whitelist(methods=["POST"])
def save_rule_group(group_data):
	"""Creates or updates a Family Rule Group from the portal and clears the rules cache."""
	company = require_rules_manager("You do not have write permission to modify rule groups.")
	fg_name = _caller_family_group(company)

	data = _parse_json_dict(group_data)
	name = (data.get("name") or "").strip()
	title = (data.get("title") or "").strip()
	if not title:
		frappe.throw(_("Rule Group title is required."))

	sort_order = cint(data.get("sort_order")) if data.get("sort_order") is not None else 10
	is_active = 1 if cint(data.get("is_active", 1)) else 0
	description = (data.get("description") or "").strip()

	if name:
		if not frappe.db.exists("Family Rule Group", name):
			frappe.throw(_("Rule Group '{0}' not found.").format(name), frappe.DoesNotExistError)
		doc = frappe.get_doc("Family Rule Group", name)
		_assert_doc_in_group(doc, fg_name, "rule group")
		doc.title = title
		doc.sort_order = sort_order
		doc.is_active = is_active
		doc.description = description
		if fg_name and hasattr(doc, "family_group") and not doc.family_group:
			doc.family_group = fg_name
		doc.flags.ignore_permissions = True
		doc.save()
	else:
		dup_flt = {"title": title}
		if fg_name:
			dup_flt["family_group"] = fg_name
		if frappe.db.exists("Family Rule Group", dup_flt):
			frappe.throw(_("A Rule Group with this title already exists."))
		doc = frappe.new_doc("Family Rule Group")
		doc.title = title
		if fg_name and hasattr(doc, "family_group"):
			doc.family_group = fg_name
		doc.sort_order = sort_order
		doc.is_active = is_active
		doc.description = description
		doc.flags.ignore_permissions = True
		doc.insert()

	clear_rules_cache(family_group=fg_name)
	return {"ok": True, "group_name": doc.name}


@frappe.whitelist(methods=["POST"])
def delete_rule_group(group_name):
	"""Deletes an empty Family Rule Group from the portal and clears the rules cache."""
	company = require_rules_manager("You do not have write permission to delete rule groups.")
	fg_name = _caller_family_group(company)

	group_name = (group_name or "").strip()
	if not group_name or not frappe.db.exists("Family Rule Group", group_name):
		frappe.throw(_("Rule Group '{0}' does not exist.").format(group_name), frappe.DoesNotExistError)

	rg_doc = frappe.get_doc("Family Rule Group", group_name)
	_assert_doc_in_group(rg_doc, fg_name, "rule group")
	count = frappe.db.count("Family Automation Rule", {"rule_group": group_name})
	if count > 0:
		frappe.throw(
			_("Cannot delete group '{0}' because it still contains {1} rule(s). Move or delete those rules first.").format(
				group_name, count
			)
		)

	frappe.delete_doc("Family Rule Group", group_name, ignore_permissions=True)
	clear_rules_cache(family_group=fg_name)
	return {"ok": True}


@frappe.whitelist()
def test_automation_rule(rule_name, limit=25):
	"""
	Dry-run evaluates a Family Automation Rule against recent submitted Journal Entry records
	(capped at today()) without modifying any ledger entries.
	"""
	from family_erp.api.portal import _hydrate_je_list

	company = require_rules_manager()
	fg_name = _caller_family_group(company)
	if not rule_name or not frappe.db.exists("Family Automation Rule", rule_name):
		frappe.throw(_("Automation Rule '{0}' does not exist.").format(rule_name), frappe.DoesNotExistError)

	rule_doc = frappe.get_doc("Family Automation Rule", rule_name)
	_assert_doc_in_group(rule_doc, fg_name, "automation rule")
	rule_dict = serialize_rule_doc(rule_doc)

	limit = min(max(cint(limit) or 25, 1), 100)
	je_rows = frappe.db.sql(
		"""
		SELECT je.name, je.posting_date, je.user_remark, je.remark, je._user_tags
		FROM `tabJournal Entry` je
		WHERE je.company = %(company)s
			AND je.docstatus = 1
			AND je.posting_date <= %(today)s
		ORDER BY je.posting_date DESC, je.creation DESC
		LIMIT %(limit)s
		""",
		{"company": company, "today": today(), "limit": limit},
		as_dict=True,
	)
	raw_notes = {r.name: (r.remark or r.user_remark or "") for r in je_rows}
	hydrated = _hydrate_je_list(je_rows)

	matches = []
	for item in hydrated:
		tx_payload = {
			"transaction_type": item.get("tx_type") or "",
			"description": item.get("description") or "",
			"source_account": item.get("from_account") or "",
			"destination_account": item.get("to_account") or "",
			"notes": raw_notes.get(item.get("name"), ""),
			"amount": item.get("amount") or 0.0,
			"tags": item.get("tags") or [],
		}
		res = evaluate_rules(tx_payload, company=company, rules=[rule_dict])
		if res["matched_rules"]:
			acts = res["matched_rules"][0]["actions"]
			matches.append(
				{
					"name": item.get("name"),
					"voucher": item.get("name"),
					"posting_date": item.get("posting_date"),
					"tx_type": item.get("tx_type"),
					"amount": item.get("amount"),
					"source_account": item.get("from_account") or "",
					"destination_account": item.get("to_account") or "",
					"from_account": item.get("from_account") or "",
					"to_account": item.get("to_account") or "",
					"description": item.get("description") or "",
					"preview_actions": acts,
					"previewed_actions": acts,
					"previewed_payload": res["payload"],
					"skipped": res["skipped"],
				}
			)

	return {
		"rule": {
			"name": rule_doc.name,
			"title": rule_doc.title,
			"rule_group": rule_doc.rule_group,
		},
		"tested_count": len(hydrated),
		"matched_count": len(matches),
		"matches": matches,
	}


@frappe.whitelist(methods=["POST"])
def preview_automation_rule(rule_data, limit=5000):
	"""Dry-run an unsaved or edited automation rule against recent pending staged rows and Journal Entries."""
	company = require_rules_manager()
	data = _parse_json_dict(rule_data)
	triggers = [
		norm_t
		for t in (data.get("triggers") or [])
		if isinstance(t, dict)
		for norm_t in [_normalize_trigger_dict(t)]
		if norm_t["trigger_value"].strip()
	]
	if not triggers:
		frappe.throw(_("Add at least one trigger with a value to preview matches."))

	synthetic_rule = {
		"name": data.get("rule_name") or "__PREVIEW__",
		"title": (data.get("title") or "Draft Rule").strip(),
		"rule_group": data.get("rule_group") or "",
		"match_all": 1 if cint(data.get("match_all", 1)) else 0,
		"stop_processing": 0,
		"triggers": [
			{
				"trigger_type": t["trigger_type"] or "description_contains",
				"trigger_value": t["trigger_value"].strip(),
				"negated": t["negated"],
			}
			for t in triggers
		],
		"actions": [
			{
				"action_type": (a.get("action_type") or "").strip(),
				"action_value": "" if a.get("action_value") is None else str(a.get("action_value") or "").strip(),
			}
			for a in (data.get("actions") or [])
			if (a.get("action_type") or "").strip()
		],
	}

	lim = max(10, min(cint(limit or 5000), 10000))
	matches = []
	matched_staged = 0
	matched_jes = 0

	# 1. Scan recent Pending/Error staged statement rows
	staged_rows = frappe.db.sql(
		"""SELECT r.tx_date, r.tx_type, r.orig_tx_type, r.amount, r.narration,
		          r.target_account, r.suggested_account, r.stage_status
		   FROM `tabStatement Staged Row` r
		   INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
		   WHERE l.company = %s AND r.stage_status IN ('Pending', 'Error')
		   ORDER BY r.tx_date DESC, r.creation DESC
		   LIMIT %s""",
		(company, lim),
		as_dict=True,
	)
	for r in staged_rows:
		eff_type = (r.get("orig_tx_type") or r.get("tx_type") or "Expense").strip()
		src_acc = r.get("target_account") if eff_type != "Income" else (r.get("suggested_account") or "")
		dst_acc = (r.get("suggested_account") or "") if eff_type != "Income" else r.get("target_account")
		payload = {
			"company": company,
			"transaction_type": r.get("tx_type") or "Expense",
			"description": r.get("narration") or "",
			"amount": flt(r.get("amount") or 0),
			"source_account": src_acc or "",
			"destination_account": dst_acc or "",
			"notes": "",
			"tags": [],
		}
		res = evaluate_rules(payload, company=company, rules=[synthetic_rule])
		if res.get("matched_rules"):
			matched_staged += 1
			if len(matches) < 30:
				after = res.get("payload") or {}
				matches.append(
					{
						"source": "Staged Row",
						"date": str(r.get("tx_date") or ""),
						"amount": flt(r.get("amount") or 0),
						"tx_type": r.get("tx_type") or "",
						"after_type": after.get("transaction_type") or "",
						"description": (r.get("narration") or "")[:90],
						"after_account": (
							after.get("destination_account")
							if (after.get("transaction_type") or "") != "Income"
							else after.get("source_account")
						)
						or "",
						"tags": after.get("tags") or [],
						"skipped": bool(res.get("skipped")),
					}
				)

	# 2. Scan recent submitted Journal Entries
	je_rows = frappe.get_all(
		"Journal Entry",
		filters={"company": company, "docstatus": 1},
		fields=["name", "posting_date", "user_remark", "total_debit", "inter_company_journal_entry_reference"],
		order_by="posting_date desc, creation desc",
		limit_page_length=lim,
	)
	if je_rows:
		je_names = [j.name for j in je_rows]
		acct_roots = {
			a.name: a.root_type
			for a in frappe.get_all("Account", filters={"company": company}, fields=["name", "root_type"], limit_page_length=0)
		}
		je_accts_map = {}
		for row in frappe.get_all(
			"Journal Entry Account",
			filters={"parent": ["in", je_names]},
			fields=["parent", "account", "debit_in_account_currency", "credit_in_account_currency"],
			limit_page_length=0,
		):
			je_accts_map.setdefault(row.parent, []).append(row)

		tags_by_je = {}
		for t_row in frappe.get_all(
			"Tag Link",
			filters={"document_type": "Journal Entry", "document_name": ["in", je_names]},
			fields=["document_name", "tag"],
			limit_page_length=0,
		):
			tags_by_je.setdefault(t_row.document_name, []).append(t_row.tag)

		for j in je_rows:
			lines = je_accts_map.get(j.name) or []
			src_acc = ""
			dst_acc = ""
			for ln in lines:
				if flt(ln.credit_in_account_currency) > 0 and not src_acc:
					src_acc = ln.account
				if flt(ln.debit_in_account_currency) > 0 and not dst_acc:
					dst_acc = ln.account
			src_root = acct_roots.get(src_acc, "")
			dst_root = acct_roots.get(dst_acc, "")
			if dst_root == "Expense":
				inferred_tx_type = "Expense"
			elif src_root == "Income":
				inferred_tx_type = "Income"
			elif src_root in ("Asset", "Liability") and dst_root in ("Asset", "Liability"):
				inferred_tx_type = "Transfer"
			else:
				inferred_tx_type = ""
			payload = {
				"company": company,
				"transaction_type": inferred_tx_type,
				"description": (j.user_remark or j.name).strip(),
				"amount": flt(j.total_debit or 0),
				"source_account": src_acc,
				"destination_account": dst_acc,
				"notes": (j.user_remark or "").strip(),
				"tags": list(tags_by_je.get(j.name) or []),
			}
			res = evaluate_rules(payload, company=company, rules=[synthetic_rule])
			if res.get("matched_rules"):
				matched_jes += 1
				if len(matches) < 30:
					after = res.get("payload") or {}
					matches.append(
						{
							"source": j.name,
							"date": str(j.posting_date or ""),
							"amount": flt(j.total_debit or 0),
							"tx_type": inferred_tx_type,
							"after_type": after.get("transaction_type") or "",
							"description": (j.user_remark or j.name)[:90],
							"after_account": after.get("destination_account") or "",
							"tags": after.get("tags") or [],
							"skipped": bool(res.get("skipped")),
						}
					)

	return {
		"ok": True,
		"scanned_staged": len(staged_rows),
		"scanned_jes": len(je_rows),
		"matched_staged": matched_staged,
		"matched_jes": matched_jes,
		"matches": matches,
	}


@frappe.whitelist(methods=["POST"])
def apply_rule_to_existing_transactions(rule_name, limit=5000):
	"""Apply a saved Family Automation Rule to matching submitted Journal Entries.

	- Tag-only changes update DocTags in place without cancelling the JE.
	- Account changes on 2-leg JEs use update_transaction() (cancel + amend + re-submit).
	- Multi-leg split JEs are skipped for account changes to preserve splits.
	"""
	from family_erp.api.portal import update_transaction

	company = require_rules_manager("You do not have write permission to apply automation rules.")
	rule_name = (rule_name or "").strip()
	if not rule_name or not frappe.db.exists("Family Automation Rule", rule_name):
		frappe.throw(_("Automation Rule not found."), frappe.DoesNotExistError)

	rule_doc = frappe.get_doc("Family Automation Rule", rule_name)
	fg_name = _caller_family_group(company)
	_assert_doc_in_group(rule_doc, fg_name, "Automation Rule")

	lim = max(1, min(cint(limit or 5000), 10000))
	synthetic_rule = {
		"name": rule_doc.name,
		"title": rule_doc.title or rule_doc.name,
		"rule_group": rule_doc.rule_group or "",
		"match_all": 1 if cint(rule_doc.match_all) else 0,
		"stop_processing": 0,
		"triggers": [
			{
				"trigger_type": t.trigger_type,
				"trigger_value": t.trigger_value,
				"negated": 1 if cint(getattr(t, "negated", 0)) else 0,
			}
			for t in (rule_doc.triggers or [])
		],
		"actions": [
			{
				"action_type": a.action_type,
				"action_value": a.action_value or "",
			}
			for a in (rule_doc.actions or [])
		],
	}

	je_rows = frappe.get_all(
		"Journal Entry",
		filters={"company": company, "docstatus": 1},
		fields=["name", "posting_date", "user_remark", "total_debit", "inter_company_journal_entry_reference"],
		order_by="posting_date desc, creation desc",
		limit_page_length=lim,
	)
	if not je_rows:
		return {"ok": True, "scanned": 0, "matched": 0, "updated": 0, "amended": 0, "tags_only": 0, "skipped_multi_leg": 0, "errors": []}

	je_names = [j.name for j in je_rows]
	acct_roots = {
		a.name: a.root_type
		for a in frappe.get_all("Account", filters={"company": company}, fields=["name", "root_type"], limit_page_length=0)
	}
	je_accts_map = {}
	for row in frappe.get_all(
		"Journal Entry Account",
		filters={"parent": ["in", je_names]},
		fields=["parent", "account", "debit_in_account_currency", "credit_in_account_currency"],
		limit_page_length=0,
	):
		je_accts_map.setdefault(row.parent, []).append(row)

	dt_tags = DocTags("Journal Entry")
	tags_by_je = {}
	for t_row in frappe.get_all(
		"Tag Link",
		filters={"document_type": "Journal Entry", "document_name": ["in", je_names]},
		fields=["document_name", "tag"],
		limit_page_length=0,
	):
		tags_by_je.setdefault(t_row.document_name, []).append(t_row.tag)

	family_tx_jes = set()
	ft_rows = frappe.db.sql(
		"""SELECT primary_journal_entry, counterparty_journal_entry
		   FROM `tabFamily Transaction`
		   WHERE docstatus = 1
		     AND (primary_journal_entry IN %s OR counterparty_journal_entry IN %s)""",
		(tuple(je_names), tuple(je_names)),
		as_dict=True,
	)
	for ft_r in ft_rows:
		if ft_r.primary_journal_entry:
			family_tx_jes.add(ft_r.primary_journal_entry)
		if ft_r.counterparty_journal_entry:
			family_tx_jes.add(ft_r.counterparty_journal_entry)

	has_remark_field = frappe.get_meta("Journal Entry").has_field("remark")

	matched = 0
	updated = 0
	amended = 0
	tags_only = 0
	skipped_multi_leg = 0
	skipped_family_tx = 0
	errors = []

	prev_skip_rules = getattr(frappe.flags, "skip_family_automation_rules", False)
	frappe.flags.skip_family_automation_rules = True
	try:
		for idx, j in enumerate(je_rows):
			lines = je_accts_map.get(j.name) or []
			src_acc = ""
			dst_acc = ""
			for ln in lines:
				if flt(ln.credit_in_account_currency) > 0 and not src_acc:
					src_acc = ln.account
				if flt(ln.debit_in_account_currency) > 0 and not dst_acc:
					dst_acc = ln.account
			src_root = acct_roots.get(src_acc, "")
			dst_root = acct_roots.get(dst_acc, "")
			if dst_root == "Expense":
				inferred_tx_type = "Expense"
			elif src_root == "Income":
				inferred_tx_type = "Income"
			elif src_root in ("Asset", "Liability") and dst_root in ("Asset", "Liability"):
				inferred_tx_type = "Transfer"
			else:
				inferred_tx_type = ""

			cur_tags = list(tags_by_je.get(j.name) or [])
			cur_desc = (j.user_remark or "").strip()
			payload = {
				"company": company,
				"transaction_type": inferred_tx_type,
				"description": cur_desc or j.name,
				"amount": flt(j.total_debit or 0),
				"source_account": src_acc,
				"destination_account": dst_acc,
				"notes": cur_desc,
				"tags": list(cur_tags),
			}
			res = evaluate_rules(payload, company=company, rules=[synthetic_rule])
			if not res.get("matched_rules"):
				continue
			matched += 1
			after = res.get("payload") or {}
			applied_action_types = {
				act.get("action_type")
				for m in res.get("matched_rules") or []
				for act in (m.get("actions") or [])
			}
			new_src = (after.get("source_account") or src_acc).strip()
			new_dst = (after.get("destination_account") or dst_acc).strip()
			new_tags = [t.strip() for t in (after.get("tags") or []) if t and t.strip()]
			new_desc = (after.get("description") or "").strip() if "set_description" in applied_action_types else cur_desc
			acct_changed = (new_src != src_acc) or (new_dst != dst_acc)
			cur_tags_map = {t.lower(): t for t in cur_tags}
			new_tags_map = {t.lower(): t for t in new_tags}
			tags_changed = set(cur_tags_map.keys()) != set(new_tags_map.keys())
			desc_changed = ("set_description" in applied_action_types) and bool(new_desc) and (new_desc != cur_desc)
			if not acct_changed and not tags_changed and not desc_changed:
				continue

			sp = f"apply_rule_{idx}"
			frappe.db.savepoint(sp)
			try:
				if acct_changed:
					if j.name in family_tx_jes or j.get("inter_company_journal_entry_reference"):
						skipped_family_tx += 1
						frappe.db.release_savepoint(sp)
						continue
					if len(lines) != 2:
						skipped_multi_leg += 1
						frappe.db.release_savepoint(sp)
						continue
					update_transaction(
						voucher=j.name,
						posting_date=str(j.posting_date),
						amount=flt(j.total_debit or 0),
						source_account=new_src,
						destination_account=new_dst,
						description=new_desc if desc_changed else (j.user_remark or ""),
						tags=",".join(new_tags) if new_tags else "",
						tx_type=after.get("transaction_type") or inferred_tx_type or "Expense",
					)
					amended += 1
					updated += 1
				else:
					if tags_changed:
						for t_low in set(cur_tags_map.keys()) - set(new_tags_map.keys()):
							dt_tags.remove(j.name, cur_tags_map[t_low])
						for t_low in set(new_tags_map.keys()) - set(cur_tags_map.keys()):
							dt_tags.add(j.name, new_tags_map[t_low])
					if desc_changed:
						updates = {"user_remark": new_desc}
						if has_remark_field:
							updates["remark"] = new_desc
						frappe.db.set_value("Journal Entry", j.name, updates, update_modified=False)
						frappe.db.sql(
							"""UPDATE `tabGL Entry`
							   SET remarks = %s
							   WHERE voucher_type = 'Journal Entry' AND voucher_no = %s""",
							(new_desc, j.name),
						)
					if tags_changed:
						tags_only += 1
					updated += 1
			except Exception as exc:
				frappe.db.rollback(save_point=sp)
				errors.append(f"{j.name}: {exc}")
	finally:
		frappe.flags.skip_family_automation_rules = prev_skip_rules

	return {
		"ok": True,
		"scanned": len(je_rows),
		"matched": matched,
		"updated": updated,
		"amended": amended,
		"tags_only": tags_only,
		"skipped_multi_leg": skipped_multi_leg,
		"skipped_family_tx": skipped_family_tx,
		"errors": errors[:10],
	}


apply_automation_rules_to_existing = apply_rule_to_existing_transactions
