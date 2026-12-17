import frappe
from frappe import _
from frappe.desk.doctype.tag.tag import DocTags
from frappe.utils import cint, cstr, flt
from family_erp.utils.tags import apply_tags_to_doc, parse_tags


def _build_je_tx_payload(doc):
	from family_erp.api.portal import _hydrate_je_list

	doc_name = getattr(doc, "name", None)
	existing_tags = parse_tags(DocTags("Journal Entry").get_tags(doc_name)) if doc_name else []

	hydrated = None
	if doc_name:
		try:
			rows = _hydrate_je_list([doc])
			if rows:
				hydrated = rows[0]
		except Exception:
			hydrated = None

	if hydrated:
		return {
			"transaction_type": hydrated.get("transaction_type") or "",
			"description": hydrated.get("description") or cstr(getattr(doc, "user_remark", "") or ""),
			"source_account": hydrated.get("source_account") or "",
			"destination_account": hydrated.get("destination_account") or "",
			"notes": cstr(getattr(doc, "user_remark", "") or ""),
			"amount": hydrated.get("amount") or 0,
			"tags": existing_tags,
		}

	source_account = ""
	destination_account = ""
	amount = 0
	for row in (getattr(doc, "accounts", None) or []):
		if getattr(row, "credit", 0) and not source_account:
			source_account = cstr(getattr(row, "account", "") or "")
			amount = amount or getattr(row, "credit", 0)
		if getattr(row, "debit", 0) and not destination_account:
			destination_account = cstr(getattr(row, "account", "") or "")
			amount = amount or getattr(row, "debit", 0)

	return {
		"transaction_type": "",
		"description": cstr(getattr(doc, "user_remark", "") or getattr(doc, "remark", "") or doc_name or ""),
		"source_account": source_account,
		"destination_account": destination_account,
		"notes": cstr(getattr(doc, "user_remark", "") or ""),
		"amount": amount,
		"tags": existing_tags,
	}


def apply_automation_rules_to_je(doc, method=None):
	if getattr(doc, "docstatus", 0) != 1:
		return []
	if getattr(frappe.flags, "_in_family_automation_rules", False):
		return []
	if getattr(frappe.flags, "skip_family_automation_rules", False):
		return []

	from family_erp.utils.rules_engine import evaluate_rules

	frappe.flags._in_family_automation_rules = True
	try:
		tx_payload = _build_je_tx_payload(doc)
		res = evaluate_rules(tx_payload, company=getattr(doc, "company", None))
		matched_rules = res.get("matched_rules") or []
		if not matched_rules:
			return []

		applied_action_types = {
			act.get("action_type")
			for m in matched_rules
			for act in (m.get("actions") or [])
		}

		doc_name = getattr(doc, "name", None)
		if doc_name:
			doc_tags = DocTags("Journal Entry")
			existing_tags = parse_tags(doc_tags.get_tags(doc_name))
			if "remove_all_tags" in applied_action_types:
				for t in existing_tags:
					doc_tags.remove(doc_name, t)
				existing_tags = []

			target_tags = parse_tags((res.get("payload") or {}).get("tags"))
			tags_to_add = [t for t in target_tags if t not in existing_tags]
			if tags_to_add:
				apply_tags_to_doc("Journal Entry", doc_name, tags_to_add)

			if "set_description" in applied_action_types:
				new_desc = cstr((res.get("payload") or {}).get("description") or "").strip()
				if new_desc and new_desc != cstr(getattr(doc, "user_remark", "") or "").strip():
					frappe.db.set_value("Journal Entry", doc_name, "user_remark", new_desc, update_modified=False)
					doc.user_remark = new_desc

		return [m["rule_name"] for m in matched_rules]
	finally:
		frappe.flags._in_family_automation_rules = False


def _apply_serialized_rule_to_existing_jes(company, serialized_rule, tag_list):
	"""Background worker to backfill tags onto existing submitted Journal Entries using rules_engine."""
	from family_erp.utils.rules_engine import evaluate_rules

	je_names = frappe.get_all(
		"Journal Entry",
		filters={"company": company, "docstatus": 1},
		pluck="name",
	)
	updated_count = 0
	for je_name in je_names:
		je_doc = frappe.get_doc("Journal Entry", je_name)
		tx_payload = _build_je_tx_payload(je_doc)
		res = evaluate_rules(tx_payload, company=company, rules=[serialized_rule])
		if res.get("matched_rules"):
			if tag_list:
				apply_tags_to_doc("Journal Entry", je_doc.name, tag_list)
			updated_count += 1
	return updated_count


def _apply_rule_to_existing_jes(company, triggers, tag_list, match_all=1):
	"""Backward-compatible wrapper to backfill tags onto existing submitted Journal Entries."""
	serialized_rule = {
		"name": "backfill-rule",
		"title": "Backfill Rule",
		"is_active": 1,
		"match_all": cint(match_all),
		"stop_processing": 0,
		"triggers": triggers or [],
		"actions": [{"action_type": "add_tag", "action_value": t} for t in (tag_list or [])],
	}
	return _apply_serialized_rule_to_existing_jes(company, serialized_rule, tag_list)


@frappe.whitelist(methods=["POST"])
def create_automation_rule_from_tx(
	title=None,
	match_text="",
	match_account="",
	tags="",
	apply_existing=1,
	rule_group=None,
	allow_conflicts=0,
):
	from family_erp.api.portal import _load_all_serialized_rules
	from family_erp.api.portal_common import resolve_portal_company
	from family_erp.utils.rules_engine import (
		clear_rules_cache,
		find_rule_conflicts,
		serialize_rule_doc,
	)
	company, can_write = resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	match_text = (match_text or "").strip()
	match_account = (match_account or "").strip()
	if not match_text and not match_account:
		frappe.throw(_("Provide a description match or account match for the rule."))

	tag_list = parse_tags(tags)
	grp = (rule_group or "").strip()
	if not grp:
		grp = frappe.db.get_value("Family Rule Group", {"is_active": 1}, "name") or frappe.db.get_value("Family Rule Group", {}, "name")
	if not grp:
		grp_doc = frappe.new_doc("Family Rule Group")
		grp_doc.title = "Portal Rules"
		grp_doc.is_active = 1
		grp_doc.flags.ignore_permissions = True
		grp_doc.insert()
		grp = grp_doc.name

	cand_triggers = []
	if match_text:
		cand_triggers.append({"trigger_type": "description_contains", "trigger_value": match_text, "negated": 0})
	if match_account:
		cand_triggers.append({"trigger_type": "source_account_is", "trigger_value": match_account, "negated": 0})
	cand_actions = [{"action_type": "add_tag", "action_value": t} for t in tag_list]

	if not cint(allow_conflicts):
		candidate = {
			"title": (title or "").strip() or f"Rule: {match_text or match_account}",
			"rule_group": grp,
			"match_all": 1,
			"triggers": cand_triggers,
			"actions": cand_actions,
		}
		conflicts = find_rule_conflicts(candidate, _load_all_serialized_rules())
		if conflicts:
			return {
				"ok": False,
				"needs_confirmation": True,
				"conflicts": conflicts,
				"message": _("Found {0} potential duplicate or conflicting rule(s).").format(len(conflicts)),
			}

	rule = frappe.new_doc("Family Automation Rule")
	rule.title = (title or "").strip() or f"Rule: {match_text or match_account}"
	rule.rule_group = grp
	rule.is_active = 1
	rule.match_all = 1

	for tr in cand_triggers:
		rule.append("triggers", tr)
	for act in cand_actions:
		rule.append("actions", act)

	rule.flags.ignore_permissions = True
	rule.insert()
	clear_rules_cache()

	backfill_queued = False
	if cint(apply_existing):
		frappe.enqueue(
			"family_erp.api.automation_rules._apply_serialized_rule_to_existing_jes",
			company=company,
			serialized_rule=serialize_rule_doc(rule),
			tag_list=tag_list,
			queue="long",
			timeout=600,
		)
		backfill_queued = True

	return {
		"ok": True,
		"rule_name": rule.name,
		"backfill_queued": backfill_queued,
	}
