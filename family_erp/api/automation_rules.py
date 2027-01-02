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
			"transaction_type": hydrated.get("tx_type") or hydrated.get("type") or "",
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
					updates = {"user_remark": new_desc}
					if frappe.get_meta("Journal Entry").has_field("remark"):
						updates["remark"] = new_desc
					frappe.db.set_value("Journal Entry", doc_name, updates, update_modified=False)
					doc.user_remark = new_desc
					if "remark" in updates:
						doc.remark = new_desc
					frappe.db.sql(
						"""UPDATE `tabGL Entry`
						   SET remarks = %s
						   WHERE voucher_type = 'Journal Entry' AND voucher_no = %s""",
						(new_desc, doc_name),
					)

		return [m["rule_name"] for m in matched_rules]
	finally:
		frappe.flags._in_family_automation_rules = False


def _apply_serialized_rule_to_existing_jes(company, serialized_rule, tag_list):
	"""Background worker to backfill tags onto existing submitted Journal Entries using rules_engine."""
	from family_erp.api.portal import _hydrate_je_list
	from family_erp.utils.rules_engine import evaluate_rules

	je_rows = frappe.get_all(
		"Journal Entry",
		filters={"company": company, "docstatus": 1},
		fields=["name", "posting_date", "user_remark", "remark", "_user_tags"],
	)
	if not je_rows:
		return 0

	hydrated_rows = _hydrate_je_list(je_rows)
	raw_notes = {r.name: cstr(r.user_remark or r.remark or "") for r in je_rows}
	updated_count = 0
	for item in hydrated_rows:
		je_name = item.get("name")
		tx_payload = {
			"transaction_type": item.get("tx_type") or item.get("type") or "",
			"description": item.get("description") or raw_notes.get(je_name, ""),
			"source_account": item.get("from_account") or item.get("source_account") or "",
			"destination_account": item.get("to_account") or item.get("destination_account") or "",
			"notes": raw_notes.get(je_name, ""),
			"amount": item.get("amount") or 0,
			"tags": item.get("tags") or [],
		}
		res = evaluate_rules(tx_payload, company=company, rules=[serialized_rule])
		if res.get("matched_rules"):
			if tag_list:
				apply_tags_to_doc("Journal Entry", je_name, tag_list)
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
	from family_erp.api.portal_rules import _caller_family_group, save_automation_rule
	from family_erp.api.portal_common import require_rules_manager
	from family_erp.utils.rules_engine import serialize_rule_doc

	company = require_rules_manager("You do not have write permission to manage automation rules.")
	fg_name = _caller_family_group(company)

	match_text = (match_text or "").strip()
	match_account = (match_account or "").strip()
	if not match_text and not match_account:
		frappe.throw(_("Provide a description match or account match for the rule."))

	tag_list = parse_tags(tags)
	grp = (rule_group or "").strip()
	grp_scope = {"family_group": fg_name} if fg_name else {"family_group": ["in", ["", None]]}
	if not grp:
		grp = (
			frappe.db.get_value("Family Rule Group", {**grp_scope, "is_active": 1}, "name")
			or frappe.db.get_value("Family Rule Group", grp_scope, "name")
		)
	if not grp:
		grp_doc = frappe.new_doc("Family Rule Group")
		grp_doc.title = "Portal Rules"
		grp_doc.is_active = 1
		if fg_name:
			grp_doc.family_group = fg_name
		grp_doc.flags.ignore_permissions = True
		grp_doc.insert()
		grp = grp_doc.name

	cand_triggers = []
	if match_text:
		cand_triggers.append({"trigger_type": "description_contains", "trigger_value": match_text, "negated": 0})
	if match_account:
		cand_triggers.append({"trigger_type": "source_or_destination_account_is", "trigger_value": match_account, "negated": 0})
	cand_actions = [{"action_type": "add_tag", "action_value": t} for t in tag_list]
	rule_title = (title or "").strip() or f"Rule: {match_text or match_account}"

	saved = save_automation_rule(
		{
			"title": rule_title,
			"rule_group": grp,
			"is_active": 1,
			"match_all": 1,
			"triggers": cand_triggers,
			"actions": cand_actions,
		},
		allow_conflicts=allow_conflicts,
	)
	if not saved.get("ok"):
		return saved

	rule_name = saved["rule_name"]
	backfill_queued = False
	if cint(apply_existing) and tag_list:
		rule_doc = frappe.get_doc("Family Automation Rule", rule_name)
		frappe.enqueue(
			"family_erp.api.automation_rules._apply_serialized_rule_to_existing_jes",
			company=company,
			serialized_rule=serialize_rule_doc(rule_doc),
			tag_list=tag_list,
			queue="long",
			timeout=600,
			enqueue_after_commit=True,
		)
		backfill_queued = True

	return {
		"ok": True,
		"rule_name": rule_name,
		"backfill_queued": backfill_queued,
	}


