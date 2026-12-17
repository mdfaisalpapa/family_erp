import frappe
from frappe import _
from frappe.utils import cint, cstr
from frappe.desk.doctype.tag.tag import DocTags


def _parse_tags(raw):
	if not raw:
		return []
	if isinstance(raw, (list, tuple)):
		parts = [cstr(x).strip() for x in raw]
	else:
		parts = [cstr(x).strip() for x in cstr(raw).split(",")]
	out = []
	for p in parts:
		if p and p not in out:
			out.append(p)
	return out


def _apply_tags(voucher_no, tags_list):
	if not voucher_no or not tags_list:
		return []
	doc_tags = DocTags("Journal Entry")
	for t in tags_list:
		clean = cstr(t).strip()
		if clean:
			doc_tags.add(voucher_no, clean)
	return _parse_tags(doc_tags.get_tags(voucher_no))


def _je_matches(je, match_text="", match_account=""):
	haystack = " ".join([
		cstr(getattr(je, "user_remark", "") or ""),
		cstr(getattr(je, "remark", "") or ""),
		cstr(getattr(je, "name", "") or ""),
	]).lower()
	if match_text and match_text.strip().lower() not in haystack:
		return False
	if match_account and match_account.strip():
		acct = match_account.strip()
		if not any(row.account == acct for row in (getattr(je, "accounts", None) or [])):
			return False
	return True


def apply_automation_rules_to_je(doc, method=None):
	if getattr(doc, "docstatus", 0) != 1:
		return []
	if getattr(frappe.flags, "_in_family_automation_rules", False):
		return []
	frappe.flags._in_family_automation_rules = True
	try:
		rules = frappe.get_all(
			"Family Automation Rule",
			filters={"is_active": 1},
			fields=["name"],
			order_by="sort_order asc, creation asc",
		)
		matched = []
		for r in rules:
			rule_doc = frappe.get_doc("Family Automation Rule", r.name)
			match_text = ""
			match_account = ""
			add_tags = []
			for tr in (rule_doc.triggers or []):
				t_type = cstr(getattr(tr, "trigger_type", "") or "").strip()
				t_val = cstr(getattr(tr, "trigger_value", "") or "").strip()
				if not t_val:
					continue
				if t_type in ("description_contains", "description_is", "description_starts", "description_ends", "notes_contains") and not match_text:
					match_text = t_val
				elif t_type in ("source_account_is", "destination_account_is") and not match_account:
					match_account = t_val
			if _je_matches(doc, match_text=match_text, match_account=match_account):
				for act in (rule_doc.actions or []):
					a_type = cstr(getattr(act, "action_type", "") or "").strip()
					a_val = cstr(getattr(act, "action_value", "") or "").strip()
					if a_type == "add_tag" and a_val:
						add_tags.extend(_parse_tags(a_val))
				if add_tags:
					_apply_tags(doc.name, add_tags)
				matched.append(rule_doc.name)
				if cint(getattr(rule_doc, "stop_processing", 0)):
					break
		return matched
	finally:
		frappe.flags._in_family_automation_rules = False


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
	from family_erp.api.portal import _load_all_serialized_rules, _resolve_portal_company
	from family_erp.utils.rules_engine import clear_rules_cache, find_rule_conflicts
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	match_text = (match_text or "").strip()
	match_account = (match_account or "").strip()
	if not match_text and not match_account:
		frappe.throw(_("Provide a description match or account match for the rule."))

	tag_list = _parse_tags(tags)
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

	updated_count = 0
	if cint(apply_existing):
		je_names = frappe.get_all(
			"Journal Entry",
			filters={"company": company, "docstatus": 1},
			pluck="name",
		)
		for je_name in je_names:
			je_doc = frappe.get_doc("Journal Entry", je_name)
			if _je_matches(je_doc, match_text=match_text, match_account=match_account):
				if tag_list:
					_apply_tags(je_doc.name, tag_list)
				updated_count += 1

	frappe.db.commit()
	return {
		"ok": True,
		"rule_name": rule.name,
		"updated_existing_count": updated_count,
	}
