import frappe
from frappe import _
from frappe.utils import cint, cstr, flt
from family_erp.utils.tags import apply_tags_to_doc, parse_tags


def _trigger_matches(je, trigger_type, trigger_value):
	"""Evaluate a single automation rule trigger against a Journal Entry."""
	t_type = cstr(trigger_type or "").strip()
	t_val = cstr(trigger_value or "").strip()
	if not t_val:
		return False

	t_val_lower = t_val.lower()
	desc_fields = [
		cstr(getattr(je, "user_remark", "") or "").strip(),
		cstr(getattr(je, "remark", "") or "").strip(),
	]
	haystack = " ".join(desc_fields).lower()

	if t_type in ("description_contains", "notes_contains"):
		return t_val_lower in haystack
	if t_type == "description_is":
		return any(f.lower() == t_val_lower for f in desc_fields if f)
	if t_type == "description_starts":
		return any(f.lower().startswith(t_val_lower) for f in desc_fields if f)
	if t_type == "description_ends":
		return any(f.lower().endswith(t_val_lower) for f in desc_fields if f)
	if t_type == "source_account_is":
		return any(
			row.account == t_val
			and flt(getattr(row, "credit_in_account_currency", 0) or getattr(row, "credit", 0)) > 0
			for row in (getattr(je, "accounts", None) or [])
		)
	if t_type == "destination_account_is":
		return any(
			row.account == t_val
			and flt(getattr(row, "debit_in_account_currency", 0) or getattr(row, "debit", 0)) > 0
			for row in (getattr(je, "accounts", None) or [])
		)
	return False


def _rule_matches_je(je, triggers, match_all=True):
	"""Evaluate a rule's trigger list against a Journal Entry."""
	valid_triggers = [tr for tr in (triggers or []) if cstr(tr.get("trigger_value") or "").strip()]
	if not valid_triggers:
		return False
	results = [
		_trigger_matches(je, tr.get("trigger_type"), tr.get("trigger_value"))
		for tr in valid_triggers
	]
	return all(results) if cint(match_all) else any(results)


def _load_active_rules():
	"""Batch-load active Family Automation Rules (in active groups) with their triggers and actions."""
	active_groups = frappe.get_all(
		"Family Rule Group",
		filters={"is_active": 1},
		pluck="name",
	)
	if not active_groups:
		return []

	rules = frappe.get_all(
		"Family Automation Rule",
		filters={"is_active": 1, "rule_group": ["in", active_groups]},
		fields=["name", "match_all", "stop_processing"],
		order_by="sort_order asc, creation asc",
	)
	if not rules:
		return []

	rule_names = [r.name for r in rules]
	triggers = frappe.get_all(
		"Family Rule Trigger",
		filters={"parent": ["in", rule_names], "parenttype": "Family Automation Rule"},
		fields=["parent", "trigger_type", "trigger_value"],
		order_by="idx asc",
	)
	actions = frappe.get_all(
		"Family Rule Action",
		filters={"parent": ["in", rule_names], "parenttype": "Family Automation Rule"},
		fields=["parent", "action_type", "action_value"],
		order_by="idx asc",
	)

	triggers_by_rule = {}
	for tr in triggers:
		triggers_by_rule.setdefault(tr.parent, []).append(tr)

	actions_by_rule = {}
	for act in actions:
		actions_by_rule.setdefault(act.parent, []).append(act)

	for r in rules:
		r["triggers"] = triggers_by_rule.get(r.name, [])
		r["actions"] = actions_by_rule.get(r.name, [])
	return rules


def apply_automation_rules_to_je(doc, method=None):
	if getattr(doc, "docstatus", 0) != 1:
		return []
	if getattr(frappe.flags, "_in_family_automation_rules", False):
		return []
	frappe.flags._in_family_automation_rules = True
	try:
		rules = _load_active_rules()
		matched = []
		for rule in rules:
			if _rule_matches_je(doc, rule["triggers"], match_all=rule.get("match_all", 1)):
				add_tags = []
				for act in rule["actions"]:
					a_type = cstr(act.get("action_type") or "").strip()
					a_val = cstr(act.get("action_value") or "").strip()
					if a_type == "add_tag" and a_val:
						add_tags.extend(parse_tags(a_val))
				if add_tags:
					apply_tags_to_doc("Journal Entry", doc.name, add_tags)
				matched.append(rule.name)
				if cint(rule.get("stop_processing", 0)):
					break
		return matched
	finally:
		frappe.flags._in_family_automation_rules = False


def _apply_rule_to_existing_jes(company, triggers, tag_list, match_all=1):
	"""Background worker to backfill tags onto existing submitted Journal Entries."""
	je_names = frappe.get_all(
		"Journal Entry",
		filters={"company": company, "docstatus": 1},
		pluck="name",
	)
	updated_count = 0
	for je_name in je_names:
		je_doc = frappe.get_doc("Journal Entry", je_name)
		if _rule_matches_je(je_doc, triggers, match_all=match_all):
			if tag_list:
				apply_tags_to_doc("Journal Entry", je_doc.name, tag_list)
			updated_count += 1
	return updated_count


@frappe.whitelist(methods=["POST"])
def create_automation_rule_from_tx(
	title=None,
	match_text="",
	match_account="",
	tags="",
	apply_existing=1,
	rule_group=None,
):
	from family_erp.api.portal_common import resolve_portal_company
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

	rule = frappe.new_doc("Family Automation Rule")
	rule.title = (title or "").strip() or f"Rule: {match_text or match_account}"
	rule.rule_group = grp
	rule.is_active = 1
	rule.match_all = 1

	triggers = []
	if match_text:
		tr = {"trigger_type": "description_contains", "trigger_value": match_text}
		rule.append("triggers", tr)
		triggers.append(tr)
	if match_account:
		tr = {"trigger_type": "source_account_is", "trigger_value": match_account}
		rule.append("triggers", tr)
		triggers.append(tr)
	for t in tag_list:
		rule.append("actions", {"action_type": "add_tag", "action_value": t})

	rule.flags.ignore_permissions = True
	rule.insert()

	backfill_queued = False
	if cint(apply_existing):
		frappe.enqueue(
			"family_erp.api.automation_rules._apply_rule_to_existing_jes",
			company=company,
			triggers=triggers,
			tag_list=tag_list,
			match_all=1,
			queue="long",
			timeout=600,
		)
		backfill_queued = True

	return {
		"ok": True,
		"rule_name": rule.name,
		"backfill_queued": backfill_queued,
	}
