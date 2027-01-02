# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import copy
import re
import frappe
from frappe.utils import cint, flt

ACTIVE_RULES_CACHE_KEY = "family_erp:active_automation_rules"


def _rules_cache_key(family_group=None):
	return f"{ACTIVE_RULES_CACHE_KEY}::{family_group}" if family_group else ACTIVE_RULES_CACHE_KEY


def clear_rules_cache(family_group=None):
	"""Clears cached active Family Automation Rules (globally and for `family_group`)."""
	cache = frappe.cache()
	cache.delete_value(ACTIVE_RULES_CACHE_KEY)
	if family_group:
		cache.delete_value(_rules_cache_key(family_group))
	else:
		# Also clear per-group cache entries when clearing globally
		try:
			from family_erp.utils.family_group import get_all_active_family_groups

			for fg in get_all_active_family_groups():
				cache.delete_value(_rules_cache_key(fg.name))
		except Exception:
			pass


def serialize_rule_doc(doc, group_title="", group_sort_order=0):
	"""Converts a Family Automation Rule Document (or dict) into a plain dict."""
	triggers = [
		{
			"trigger_type": (t.get("trigger_type") or "").strip(),
			"trigger_value": "" if t.get("trigger_value") is None else str(t.get("trigger_value")),
			"negated": cint(t.get("negated")),
		}
		for t in (doc.get("triggers") or [])
	]
	actions = [
		{
			"action_type": (a.get("action_type") or "").strip(),
			"action_value": "" if a.get("action_value") is None else str(a.get("action_value")),
		}
		for a in (doc.get("actions") or [])
	]
	return {
		"name": doc.get("name"),
		"title": doc.get("title") or "",
		"rule_group": doc.get("rule_group") or "",
		"group_title": group_title or doc.get("rule_group") or "",
		"group_sort_order": cint(group_sort_order),
		"sort_order": cint(doc.get("sort_order")),
		"match_all": cint(doc.get("match_all", 1)),
		"stop_processing": cint(doc.get("stop_processing", 0)),
		"triggers": triggers,
		"actions": actions,
	}


def get_active_rules(family_group=None, company=None):
	"""
	Returns active Family Automation Rules belonging to active Family Rule Groups,
	scoped to `family_group` (resolved from `company` when provided),
	ordered by group.sort_order ASC, rule.sort_order ASC, rule.name ASC, cached via frappe.cache().
	"""
	if not family_group and company:
		try:
			from family_erp.utils.family_group import get_family_group_for_company

			fg = get_family_group_for_company(company)
			family_group = fg.name if fg else None
		except Exception:
			family_group = None
		# Never fall back to global cross-tenant rules when a company fails to resolve a Family Group
		if not family_group:
			return []

	cache_key = _rules_cache_key(family_group)
	cached = frappe.cache().get_value(cache_key)
	if isinstance(cached, list):
		return cached

	group_filters = {"is_active": 1}
	if family_group:
		group_filters["family_group"] = family_group
	groups = frappe.get_all(
		"Family Rule Group",
		filters=group_filters,
		fields=["name", "title", "sort_order"],
	)
	if not groups:
		frappe.cache().set_value(cache_key, [])
		return []

	group_map = {g.name: g for g in groups}
	rule_filters = {"is_active": 1, "rule_group": ["in", list(group_map.keys())]}
	if family_group:
		rule_filters["family_group"] = family_group
	rules = frappe.get_all(
		"Family Automation Rule",
		filters=rule_filters,
		fields=["name", "title", "rule_group", "sort_order", "match_all", "stop_processing"],
	)
	if not rules:
		frappe.cache().set_value(cache_key, [])
		return []

	rule_names = [r.name for r in rules]
	trigger_rows = frappe.get_all(
		"Family Rule Trigger",
		filters={"parenttype": "Family Automation Rule", "parent": ["in", rule_names]},
		fields=["parent", "trigger_type", "trigger_value", "negated", "idx"],
		order_by="idx asc",
	)
	action_rows = frappe.get_all(
		"Family Rule Action",
		filters={"parenttype": "Family Automation Rule", "parent": ["in", rule_names]},
		fields=["parent", "action_type", "action_value", "idx"],
		order_by="idx asc",
	)

	trig_by_rule = {}
	for t in trigger_rows:
		trig_by_rule.setdefault(t.parent, []).append(
			{
				"trigger_type": (t.trigger_type or "").strip(),
				"trigger_value": "" if t.trigger_value is None else str(t.trigger_value),
				"negated": cint(t.negated),
			}
		)

	act_by_rule = {}
	for a in action_rows:
		act_by_rule.setdefault(a.parent, []).append(
			{
				"action_type": (a.action_type or "").strip(),
				"action_value": "" if a.action_value is None else str(a.action_value),
			}
		)

	out = []
	for r in rules:
		grp = group_map.get(r.rule_group)
		out.append(
			{
				"name": r.name,
				"title": r.title or "",
				"rule_group": r.rule_group,
				"group_title": grp.title if grp else r.rule_group,
				"group_sort_order": cint(grp.sort_order) if grp else 0,
				"sort_order": cint(r.sort_order),
				"match_all": cint(r.match_all),
				"stop_processing": cint(r.stop_processing),
				"triggers": trig_by_rule.get(r.name, []),
				"actions": act_by_rule.get(r.name, []),
			}
		)

	out.sort(key=lambda x: (x["group_sort_order"], x["sort_order"], x["name"] or ""))
	frappe.cache().set_value(cache_key, out)
	return out


def _normalize_tags(raw_tags):
	if not raw_tags:
		return []
	if isinstance(raw_tags, (list, tuple, set)):
		parts = [str(x).strip() for x in raw_tags]
	else:
		parts = [x.strip() for x in str(raw_tags).split(",")]
	seen = []
	lower_seen = set()
	for p in parts:
		if p and p.lower() not in lower_seen:
			seen.append(p)
			lower_seen.add(p.lower())
	return seen


def _pipe_tokens(raw_val):
	"""Splits pipe-separated OR keywords, stripping whitespace and ignoring empty tokens."""
	return [tok.strip().lower() for tok in raw_val.split("|") if tok.strip()]


_BLANK_ACCT_TOKENS = {"blank", "empty", "(blank)", "none"}


def _match_expr_contains(haystack, raw_val, collapse_ws=False):
	"""Matches pipe-separated OR groups where '&' requires ALL terms in a group."""
	hay = re.sub(r"\s+", " ", haystack).strip() if collapse_ws else haystack
	for or_group in _pipe_tokens(raw_val):
		and_terms = [p.strip() for p in or_group.split("&") if p.strip()]
		if collapse_ws:
			and_terms = [re.sub(r"\s+", " ", p).strip() for p in and_terms]
		if and_terms and all(term in hay for term in and_terms):
			return True
	return False


def _match_account_trigger(acct_val, raw_val):
	"""Matches an account against a value or pipe-separated list (e.g. 'blank | (no name) - FH')."""
	val_s = "" if raw_val is None else str(raw_val).strip()
	if not val_s:
		return acct_val == ""
	for tok in _pipe_tokens(val_s):
		if tok in _BLANK_ACCT_TOKENS:
			if acct_val == "":
				return True
		elif acct_val == tok:
			return True
	return False


def _match_trigger(trigger, payload):
	t_type = (trigger.get("trigger_type") or "").strip()
	raw_val = "" if trigger.get("trigger_value") is None else str(trigger.get("trigger_value")).strip()
	val_l = raw_val.lower()
	negated = cint(trigger.get("negated")) == 1

	desc = str(payload.get("description") or "").strip()
	desc_l = desc.lower()
	tx_type = str(payload.get("transaction_type") or "").strip().lower()
	src_acct = str(payload.get("source_account") or "").strip().lower()
	dst_acct = str(payload.get("destination_account") or "").strip().lower()
	notes_l = str(payload.get("notes") or "").lower()

	matched = False
	if t_type == "transaction_type":
		matched = tx_type == val_l
	elif t_type == "description_contains":
		matched = _match_expr_contains(desc_l, raw_val, collapse_ws=True)
	elif t_type == "description_is":
		tokens = _pipe_tokens(raw_val)
		matched = desc_l in tokens if tokens else desc_l == val_l
	elif t_type == "description_starts":
		tokens = _pipe_tokens(raw_val)
		matched = any(desc_l.startswith(tok) for tok in tokens)
	elif t_type == "description_ends":
		tokens = _pipe_tokens(raw_val)
		matched = any(desc_l.endswith(tok) for tok in tokens)
	elif t_type == "source_account_is":
		matched = _match_account_trigger(src_acct, raw_val)
	elif t_type == "destination_account_is":
		matched = _match_account_trigger(dst_acct, raw_val)
	elif t_type == "source_or_destination_account_is":
		matched = _match_account_trigger(src_acct, raw_val) or _match_account_trigger(dst_acct, raw_val)
	elif t_type == "notes_contains":
		matched = _match_expr_contains(notes_l, raw_val, collapse_ws=False)
	elif t_type == "amount_is":
		amt_raw = payload.get("amount")
		if amt_raw not in (None, "") and raw_val:
			try:
				target = float(raw_val)
				matched = abs(flt(amt_raw) - target) < 0.005
			except (TypeError, ValueError):
				matched = str(amt_raw).strip().lower() == val_l
	elif t_type == "tag_is":
		tags_l = {t.lower() for t in _normalize_tags(payload.get("tags"))}
		tokens = _pipe_tokens(raw_val)
		matched = any(tok in tags_l for tok in tokens) if tokens else (val_l in tags_l)

	return (not matched) if negated else matched


_evaluate_trigger = _match_trigger


def _rule_matches(rule, payload):
	triggers = rule.get("triggers") or []
	if not triggers:
		return False
	if cint(rule.get("match_all", 1)):
		return all(_match_trigger(t, payload) for t in triggers)
	return any(_match_trigger(t, payload) for t in triggers)


def _match_credit_card_by_due(company, amount, tolerance=1.0):
	"""Return the unique Credit Card account whose owed balance (Cr - Dr) matches amount within tolerance."""
	if not company:
		return ""
	amt = flt(amount)
	if amt <= 0:
		return ""
	tol = max(0.0, flt(tolerance))
	cc_accts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "disabled": 0},
		or_filters=[
			["account_name", "like", "Credit Card%"],
			["parent_account", "like", "%Credit Card%"],
		],
		pluck="name",
	)
	if not cc_accts:
		return ""
	rows = frappe.db.sql(
		"""SELECT account, ROUND(COALESCE(SUM(credit - debit), 0), 2) AS owed
		   FROM `tabGL Entry`
		   WHERE company = %s AND is_cancelled = 0 AND account IN %s
		   GROUP BY account""",
		(company, tuple(cc_accts)),
		as_dict=True,
	)
	matches = []
	for r in rows:
		owed = flt(r.owed)
		if owed <= 0:
			continue
		diff = abs(owed - amt)
		if diff <= tol:
			matches.append((diff, r.account))
	if not matches:
		return ""
	matches.sort(key=lambda x: x[0])
	if len(matches) >= 2 and abs(matches[0][0] - matches[1][0]) < 0.005:
		return ""
	return matches[0][1]


def _apply_rule_actions(rule, payload):
	skipped = False
	applied = []
	for act in rule.get("actions") or []:
		a_type = (act.get("action_type") or "").strip()
		a_val = "" if act.get("action_value") is None else str(act.get("action_value")).strip()

		if a_type == "set_source_account":
			payload["source_account"] = a_val
		elif a_type == "set_destination_account":
			payload["destination_account"] = a_val
		elif a_type == "set_source_or_destination_account":
			if a_val:
				cur_src = str(payload.get("source_account") or "").strip()
				cur_dst = str(payload.get("destination_account") or "").strip()
				cur_src_l = cur_src.lower()
				cur_dst_l = cur_dst.lower()
				matched_acct_vals = set()
				for tr in rule.get("triggers") or []:
					tt = (tr.get("trigger_type") or "").strip()
					if tt in _ACCOUNT_TRIGGER_TYPES and not cint(tr.get("negated")):
						raw_tv = "" if tr.get("trigger_value") is None else str(tr.get("trigger_value"))
						for tok in raw_tv.split("|"):
							clean_tok = tok.strip().lower()
							if clean_tok:
								matched_acct_vals.add(clean_tok)
				if cur_src_l and cur_src_l in matched_acct_vals:
					payload["source_account"] = a_val
				elif cur_dst_l and cur_dst_l in matched_acct_vals:
					payload["destination_account"] = a_val
				elif not cur_src_l and (matched_acct_vals & {"blank", "empty", "none", "(blank)"}):
					payload["source_account"] = a_val
				elif not cur_dst_l and (matched_acct_vals & {"blank", "empty", "none", "(blank)"}):
					payload["destination_account"] = a_val
				elif "uncategorized" in cur_src_l:
					payload["source_account"] = a_val
				elif "uncategorized" in cur_dst_l:
					payload["destination_account"] = a_val
				else:
					orig_type = str(payload.get("transaction_type") or "").strip().lower()
					if orig_type in ("income", "deposit"):
						payload["source_account"] = a_val
					else:
						payload["destination_account"] = a_val
		elif a_type == "convert_transfer":
			orig_type = str(payload.get("transaction_type") or "").strip().lower()
			payload["transaction_type"] = "Transfer"
			if a_val:
				cur_src = str(payload.get("source_account") or "").strip().lower()
				cur_dst = str(payload.get("destination_account") or "").strip().lower()
				if orig_type in ("income", "deposit"):
					payload["source_account"] = a_val
				elif orig_type == "transfer" and cur_src == a_val.lower() and cur_dst != a_val.lower():
					# Already converted as an inflow transfer; preserve destination_account.
					payload["source_account"] = a_val
				else:
					payload["destination_account"] = a_val
		elif a_type == "match_credit_card_due":
			tol = 1.0
			if a_val != "":
				try:
					tol = max(0.0, flt(a_val))
				except Exception:
					tol = 1.0
			matched_cc = _match_credit_card_by_due(payload.get("company"), payload.get("amount"), tol)
			if matched_cc:
				payload["transaction_type"] = "Transfer"
				payload["destination_account"] = matched_cc
				a_val = matched_cc
			else:
				continue
		elif a_type == "add_tag":
			if a_val:
				cur_tags = _normalize_tags(payload.get("tags"))
				if a_val.lower() not in {t.lower() for t in cur_tags}:
					cur_tags.append(a_val)
				payload["tags"] = cur_tags
		elif a_type == "remove_all_tags":
			payload["tags"] = []
		elif a_type == "set_description":
			payload["description"] = a_val
		elif a_type == "set_amount":
			import math

			if not a_val:
				continue
			try:
				raw_f = float(a_val)
				if not math.isfinite(raw_f):
					continue
				parsed_amt = flt(raw_f, 2)
			except (TypeError, ValueError):
				continue
			if parsed_amt <= 0:
				continue
			payload["amount"] = parsed_amt
		elif a_type == "skip_transaction":
			skipped = True
			applied.append({"action_type": a_type, "action_value": a_val})
			break
		else:
			continue

		applied.append({"action_type": a_type, "action_value": a_val})
	return skipped, applied


def evaluate_rules(tx_payload, company=None, rules=None):
	"""
	Evaluates active automation rules (or provided rules) against tx_payload in priority order.
	Returns {"payload": mutated_payload, "matched_rules": [...], "skipped": bool}.
	"""
	mutated = copy.deepcopy(tx_payload or {})
	mutated["tags"] = _normalize_tags(mutated.get("tags"))
	if company and not mutated.get("company"):
		mutated["company"] = company

	rule_list = rules if rules is not None else get_active_rules(company=company)
	matched_rules = []
	skipped = False

	for rule in rule_list:
		if not _rule_matches(rule, mutated):
			continue
		rule_skipped, applied_actions = _apply_rule_actions(rule, mutated)
		if rule_skipped:
			skipped = True
		matched_rules.append(
			{
				"rule_name": rule.get("name"),
				"title": rule.get("title"),
				"rule_group": rule.get("rule_group"),
				"actions": applied_actions,
			}
		)
		if cint(rule.get("stop_processing")):
			break

	return {
		"payload": mutated,
		"matched_rules": matched_rules,
		"skipped": skipped,
	}


_DESC_TRIGGER_TYPES = {
	"description_contains",
	"description_is",
	"description_starts",
	"description_ends",
}
_PRIMARY_OVERLAP_TYPES = _DESC_TRIGGER_TYPES | {"notes_contains", "tag_is"}
_ACCOUNT_TRIGGER_TYPES = {"source_account_is", "destination_account_is", "source_or_destination_account_is"}
_CONFLICT_ACTION_TYPES = {
	"set_destination_account",
	"set_source_account",
	"set_source_or_destination_account",
	"convert_transfer",
	"match_credit_card_due",
	"set_description",
	"set_amount",
}


def _norm_trigger_tuple(tr):
	t_type = (tr.get("trigger_type") or "").strip()
	t_val = "" if tr.get("trigger_value") is None else str(tr.get("trigger_value")).strip().lower()
	neg = cint(tr.get("negated"))
	if "|" in t_val:
		t_val = "|".join(sorted(set(_pipe_tokens(t_val))))
	return (t_type, t_val, neg)


def _norm_triggers_key(rule):
	trigs = sorted(_norm_trigger_tuple(t) for t in (rule.get("triggers") or []))
	return (cint(rule.get("match_all", 1)), tuple(trigs))


def _pos_values(rule, t_type):
	return [
		("" if t.get("trigger_value") is None else str(t.get("trigger_value")).strip().lower())
		for t in (rule.get("triggers") or [])
		if (t.get("trigger_type") or "").strip() == t_type and not cint(t.get("negated"))
	]


def _neg_values(rule, t_type):
	return [
		("" if t.get("trigger_value") is None else str(t.get("trigger_value")).strip().lower())
		for t in (rule.get("triggers") or [])
		if (t.get("trigger_type") or "").strip() == t_type and cint(t.get("negated"))
	]


def _tokens_overlap(vals_a, vals_b):
	toks_a = [tok for v in vals_a for tok in (_pipe_tokens(v) or [v]) if tok]
	toks_b = [tok for v in vals_b for tok in (_pipe_tokens(v) or [v]) if tok]
	for a in toks_a:
		for b in toks_b:
			if a == b or a in b or b in a:
				return True
	return False


def _parse_amount_key(val):
	"""Parse amount_is value into a rounded float when numeric, else lowercased string."""
	s = "" if val is None else str(val).strip()
	if not s:
		return None
	try:
		return round(float(s), 2)
	except (TypeError, ValueError):
		return s.lower()


def _parse_and_frozenset(expr):
	"""Parse an '&'-separated AND expression into a frozenset of lowercased non-empty terms."""
	return frozenset(p.strip().lower() for p in str(expr or "").split("&") if p.strip())


def _rules_disjoint(r1, r2):
	r1_all = cint(r1.get("match_all", 1))
	r2_all = cint(r2.get("match_all", 1))
	if r1_all and r2_all:
		for t_type in ("transaction_type", "source_account_is", "destination_account_is"):
			if t_type in ("source_account_is", "destination_account_is"):
				v1 = {tok for v in _pos_values(r1, t_type) for tok in _pipe_tokens(v)}
				v2 = {tok for v in _pos_values(r2, t_type) for tok in _pipe_tokens(v)}
				n1 = {tok for v in _neg_values(r1, t_type) for tok in _pipe_tokens(v)}
				n2 = {tok for v in _neg_values(r2, t_type) for tok in _pipe_tokens(v)}
			else:
				v1 = set(_pos_values(r1, t_type)) - {""}
				v2 = set(_pos_values(r2, t_type)) - {""}
				n1 = set(_neg_values(r1, t_type)) - {""}
				n2 = set(_neg_values(r2, t_type)) - {""}
			if v1 and v2 and not (v1 & v2):
				return True
			if v1 and v1.issubset(n2):
				return True
			if v2 and v2.issubset(n1):
				return True

		# Also check `source_or_destination_account_is` disjointness (including against
		# single-sided account triggers whose transfer target does not overlap either).
		sd1 = {tok for v in _pos_values(r1, "source_or_destination_account_is") for tok in _pipe_tokens(v)}
		sd2 = {tok for v in _pos_values(r2, "source_or_destination_account_is") for tok in _pipe_tokens(v)}
		if sd1 and sd2 and not (sd1 & sd2):
			return True
		for sd_set, other_rule in ((sd1, r2), (sd2, r1)):
			if not sd_set:
				continue
			o_src = {tok for v in _pos_values(other_rule, "source_account_is") for tok in _pipe_tokens(v)}
			o_dst = {tok for v in _pos_values(other_rule, "destination_account_is") for tok in _pipe_tokens(v)}
			if o_src and not (sd_set & o_src):
				o_ct = {
					(a.get("action_value") or "").strip().lower()
					for a in (other_rule.get("actions") or [])
					if (a.get("action_type") or "").strip().lower() == "convert_transfer"
				}
				if o_ct and not (sd_set & o_ct):
					return True
			if o_dst and not (sd_set & o_dst):
				o_src_all = o_src
				if not o_src_all:
					# e.g. dst is Card A (not in sd_set) and rule is a skip/expense (no overlapping src)
					o_acts = {(a.get("action_type") or "").strip().lower() for a in (other_rule.get("actions") or [])}
					if o_acts == {"skip_transaction"}:
						return True

	a1 = [k for k in (_parse_amount_key(v) for v in _pos_values(r1, "amount_is")) if k is not None]
	a2 = [k for k in (_parse_amount_key(v) for v in _pos_values(r2, "amount_is")) if k is not None]
	if r1_all and r2_all and a1 and a2 and not (set(a1) & set(a2)):
		return True
	na1 = {k for k in (_parse_amount_key(v) for v in _neg_values(r1, "amount_is")) if k is not None}
	na2 = {k for k in (_parse_amount_key(v) for v in _neg_values(r2, "amount_is")) if k is not None}
	if r2_all and a1 and (set(a1) & na2):
		return True
	if r1_all and a2 and (set(a2) & na1):
		return True

	# Explicit NOT description_contains covering every overlapping description_contains token
	def _neg_excludes_pos_group(neg_groups, pos_group):
		for ng in neg_groups:
			if ng and all(any(nt in pt for pt in pos_group) for nt in ng):
				return True
		return False

	def _pos_groups_overlap(g1, g2):
		return bool(g1 and g2 and any(t1 in t2 or t2 in t1 for t1 in g1 for t2 in g2))

	if r1_all and r2_all:
		neg_d1 = [fs for fs in (_parse_and_frozenset(tok) for v in _neg_values(r1, "description_contains") for tok in _pipe_tokens(v)) if fs]
		pos_d1 = [fs for fs in (_parse_and_frozenset(tok) for v in _pos_values(r1, "description_contains") for tok in _pipe_tokens(v)) if fs]
		pos_d2 = [fs for fs in (_parse_and_frozenset(tok) for v in _pos_values(r2, "description_contains") for tok in _pipe_tokens(v)) if fs]
		ov_d2 = [pd for pd in pos_d2 if not pos_d1 or any(_pos_groups_overlap(p1, pd) for p1 in pos_d1)]
		if neg_d1 and ov_d2 and all(_neg_excludes_pos_group(neg_d1, pd) for pd in ov_d2):
			return True

		neg_d2 = [fs for fs in (_parse_and_frozenset(tok) for v in _neg_values(r2, "description_contains") for tok in _pipe_tokens(v)) if fs]
		ov_d1 = [pd for pd in pos_d1 if not pos_d2 or any(_pos_groups_overlap(p2, pd) for p2 in pos_d2)]
		if neg_d2 and ov_d1 and all(_neg_excludes_pos_group(neg_d2, pd) for pd in ov_d1):
			return True

	if r1_all and r2_all:
		n1 = [v for v in _pos_values(r1, "notes_contains") if v]
		n2 = [v for v in _pos_values(r2, "notes_contains") if v]
		if n1 and n2 and not _tokens_overlap(n1, n2):
			return True

	return False


def _desc_tokens_overlap(ty1, a, ty2, b):
	if ty1 == "description_is" and ty2 == "description_is":
		return a == b
	fs_a = _parse_and_frozenset(a)
	fs_b = _parse_and_frozenset(b)
	if not fs_a or not fs_b:
		return False
	if ty1 == "description_is":
		if ty2 == "description_starts":
			return all(a.startswith(t) for t in fs_b)
		if ty2 == "description_ends":
			return all(a.endswith(t) for t in fs_b)
		return all(t in a for t in fs_b)
	if ty2 == "description_is":
		if ty1 == "description_starts":
			return all(b.startswith(t) for t in fs_a)
		if ty1 == "description_ends":
			return all(b.endswith(t) for t in fs_a)
		return all(t in b for t in fs_a)
	if len(fs_a) > 1 or len(fs_b) > 1:
		return any(x == y or x in y or y in x for x in fs_a for y in fs_b)
	return a == b or a in b or b in a


def _find_trigger_overlap_reason(r1, r2):
	def _extract(rule, allowed):
		return [
			((t.get("trigger_type") or "").strip(), ("" if t.get("trigger_value") is None else str(t.get("trigger_value")).strip().lower()))
			for t in (rule.get("triggers") or [])
			if not cint(t.get("negated")) and (t.get("trigger_type") or "").strip() in allowed
		]

	d1 = _extract(r1, _DESC_TRIGGER_TYPES)
	d2 = _extract(r2, _DESC_TRIGGER_TYPES)
	if d1 and d2:
		for ty1, v1 in d1:
			toks1 = _pipe_tokens(v1) or ([v1] if v1 else [])
			for ty2, v2 in d2:
				toks2 = _pipe_tokens(v2) or ([v2] if v2 else [])
				for a in toks1:
					fs_a = _parse_and_frozenset(a)
					if not fs_a or all(len(t) < 2 for t in fs_a):
						continue
					for b in toks2:
						fs_b = _parse_and_frozenset(b)
						if not fs_b or all(len(t) < 2 for t in fs_b):
							continue
						if _desc_tokens_overlap(ty1, a, ty2, b):
							return f"Overlapping description: '{a}' vs '{b}'"
		if cint(r1.get("match_all", 1)) and cint(r2.get("match_all", 1)):
			return None

	p1 = _extract(r1, _PRIMARY_OVERLAP_TYPES)
	p2 = _extract(r2, _PRIMARY_OVERLAP_TYPES)
	for ty1, v1 in p1:
		if ty1 in _DESC_TRIGGER_TYPES:
			continue
		toks1 = _pipe_tokens(v1) or ([v1] if v1 else [])
		for ty2, v2 in p2:
			if ty1 != ty2:
				continue
			toks2 = _pipe_tokens(v2) or ([v2] if v2 else [])
			for a in toks1:
				for b in toks2:
					if len(a) < 2 or len(b) < 2:
						continue
					if a == b or a in b or b in a:
						return f"Overlapping {ty1}: '{a}' vs '{b}'"

	# Only treat shared account triggers as an overlap when neither rule narrows by description/notes/tag
	if not p1 and not p2:
		a1 = _extract(r1, _ACCOUNT_TRIGGER_TYPES)
		a2 = _extract(r2, _ACCOUNT_TRIGGER_TYPES)
		for ty1, v1 in a1:
			for ty2, v2 in a2:
				if ty1 == ty2 and v1 and v1 == v2:
					return f"Overlapping {ty1}: '{v1}'"
	return None


def _actions_conflict(r1, r2):
	map1 = {}
	for a in (r1.get("actions") or []):
		at = (a.get("action_type") or "").strip()
		av = "" if a.get("action_value") is None else str(a.get("action_value")).strip().lower()
		map1.setdefault(at, set()).add(av)

	map2 = {}
	for a in (r2.get("actions") or []):
		at = (a.get("action_type") or "").strip()
		av = "" if a.get("action_value") is None else str(a.get("action_value")).strip().lower()
		map2.setdefault(at, set()).add(av)

	if ("skip_transaction" in map1) != ("skip_transaction" in map2) and (map1 and map2):
		return True

	_set_acct_actions = ("set_destination_account", "set_source_account", "set_source_or_destination_account")
	if ("convert_transfer" in map1 and any(k in map2 for k in _set_acct_actions)) or (
		"convert_transfer" in map2 and any(k in map1 for k in _set_acct_actions)
	):
		return True

	for at in _CONFLICT_ACTION_TYPES:
		if at in map1 and at in map2 and map1[at] != map2[at]:
			return True
	return False


def _actions_summary(rule):
	parts = []
	for a in (rule.get("actions") or []):
		at = (a.get("action_type") or "").strip()
		av = "" if a.get("action_value") is None else str(a.get("action_value")).strip()
		parts.append(f"{at}: {av}" if av else at)
	return ", ".join(parts)


def _is_cc_match_suspense_pair(r1, r2):
	"""Return True when one rule is `match_credit_card_due` and the other is a
	`convert_transfer` fallback into a Suspense account (intentional pairing)."""
	def _kinds(r):
		has_match = False
		has_suspense = False
		for a in (r.get("actions") or []):
			at = (a.get("action_type") or "").strip().lower()
			av = (a.get("action_value") or "").strip().lower()
			if at == "match_credit_card_due":
				has_match = True
			elif at == "convert_transfer" and "suspense" in av:
				has_suspense = True
		return has_match, has_suspense

	m1, s1 = _kinds(r1)
	m2, s2 = _kinds(r2)
	return (m1 and s2) or (m2 and s1)


def find_rule_conflicts(candidate_rule, existing_rules, exclude_name=None):
	"""Finds exact duplicates, action conflicts, and overlapping triggers for candidate_rule."""
	cand_key = _norm_triggers_key(candidate_rule)
	conflicts = []
	for ex in (existing_rules or []):
		ex_name = ex.get("name")
		if exclude_name and ex_name == exclude_name:
			continue
		if _rules_disjoint(candidate_rule, ex):
			continue
		if _is_cc_match_suspense_pair(candidate_rule, ex):
			continue

		if cand_key == _norm_triggers_key(ex) and cand_key[1]:
			kind = "exact_duplicate"
			reason = "Exact duplicate trigger set"
		else:
			overlap_reason = _find_trigger_overlap_reason(candidate_rule, ex)
			if not overlap_reason:
				continue
			if _actions_conflict(candidate_rule, ex):
				kind = "action_conflict"
				reason = f"{overlap_reason} with conflicting actions"
			else:
				kind = "overlap"
				reason = overlap_reason

		conflicts.append(
			{
				"rule_name": ex_name,
				"title": ex.get("title") or "",
				"rule_group": ex.get("rule_group") or "",
				"is_active": cint(ex.get("is_active", 1)),
				"kind": kind,
				"reason": reason,
				"actions_summary": _actions_summary(ex),
			}
		)
	return conflicts


def _norm_actions_key(rule):
	acts = []
	for a in (rule.get("actions") or []):
		at = (a.get("action_type") or "").strip().lower()
		av = "" if a.get("action_value") is None else str(a.get("action_value")).strip().lower()
		if at:
			acts.append((at, av))
	return tuple(sorted(acts))


def _merge_pipe_values(existing_val, new_val):
	merged = []
	seen = set()
	for raw in (existing_val, new_val):
		for part in str(raw or "").split("|"):
			clean = part.strip()
			if clean and clean.lower() not in seen:
				seen.add(clean.lower())
				merged.append(clean)
	return " | ".join(merged)


_MERGE_STOPWORDS = {
	"bank", "card", "credit", "debit", "funds", "from", "with", "your", "this",
	"that", "payment", "transfer", "alert", "purchase", "expense", "income",
	"refund", "india", "limited", "private", "chennai", "mumbai", "bangalore",
	"hdfc", "icici", "axis", "sbi", "kotak", "canara", "union", "aubank",
	"validhdfc", "okhdfcbank", "okaxis", "okicici", "oksbi", "paytm", "ybl", "ibl",
	"upi", "neft", "imps", "rtgs", "nach", "pos", "atm", "txn", "ref", "info",
}


def _extract_merge_tokens(text):
	out = set()
	for tok in re.findall(r"[a-z0-9]{3,}", str(text or "").lower()):
		if tok.isdigit() or tok in _MERGE_STOPWORDS:
			continue
		if len(tok) >= 4 or tok in {"brk", "ncl", "tneb", "lic", "sip", "nps", "ppf", "emi", "gpay"}:
			out.add(tok)
	return out


def _trigger_account_set(trigs):
	accts = set()
	for t in (trigs or []):
		if cint(t.get("negated")):
			continue
		tt = (t.get("trigger_type") or "").strip()
		if tt in _ACCOUNT_TRIGGER_TYPES:
			for part in str(t.get("trigger_value") or "").split("|"):
				c = part.strip().lower()
				if c:
					accts.add(c)
	return accts


def find_mergeable_rules(candidate_rule, existing_rules, exclude_name=None):
	"""
	Finds existing rules where adding a '|' value would suffice instead of creating
	a brand-new rule:
	  1. Exact-action matches (same actions & other triggers)
	  2. Proactive similarity matches (shared meaningful description tokens and/or account)
	     so the Rule Editor suggests extending existing rules even before an action is picked.
	"""
	cand_actions = _norm_actions_key(candidate_rule)
	cand_trigs = candidate_rule.get("triggers") or []
	if not cand_trigs or any(cint(t.get("negated")) for t in cand_trigs):
		return []

	def _sig(trigs, skip_type):
		return tuple(sorted(
			(
				(t.get("trigger_type") or "").strip(),
				"" if t.get("trigger_value") is None else str(t.get("trigger_value")).strip().lower(),
			)
			for t in trigs
			if (t.get("trigger_type") or "").strip() != skip_type
		))

	def _single_val(trigs, t_type):
		vals = [
			"" if t.get("trigger_value") is None else str(t.get("trigger_value")).strip()
			for t in trigs
			if (t.get("trigger_type") or "").strip() == t_type
		]
		return vals[0] if len(vals) == 1 and vals[0] else None

	suggestions = []
	suggested_names = set()

	# Pass 1: exact same actions (original strict merge suggestion)
	if cand_actions and cint(candidate_rule.get("match_all", 1)):
		for ex in (existing_rules or []):
			ex_name = ex.get("name")
			if exclude_name and ex_name == exclude_name:
				continue
			if not cint(ex.get("is_active", 1)) or not cint(ex.get("match_all", 1)):
				continue
			if _norm_actions_key(ex) != cand_actions:
				continue
			ex_trigs = ex.get("triggers") or []
			if not ex_trigs or any(cint(t.get("negated")) for t in ex_trigs):
				continue

			for field_type, label in (
				("description_contains", "Description Contains"),
				("source_account_is", "Source Account Is"),
				("destination_account_is", "Destination Account Is"),
				("source_or_destination_account_is", "Source or Destination Account Is"),
			):
				cand_v = _single_val(cand_trigs, field_type)
				ex_v = _single_val(ex_trigs, field_type)
				if not cand_v or not ex_v:
					continue
				if _sig(cand_trigs, field_type) != _sig(ex_trigs, field_type):
					continue
				merged = _merge_pipe_values(ex_v, cand_v)
				if merged.lower() == ex_v.lower():
					reason = f"Already covered by {label} (same actions)"
				else:
					reason = f"Same actions — extend {label} with '|' instead of creating a new rule"
				suggestions.append(
					{
						"rule_name": ex_name,
						"title": ex.get("title") or "",
						"rule_group": ex.get("rule_group") or "",
						"is_active": cint(ex.get("is_active", 1)),
						"kind": "merge_suggestion",
						"merge_field": field_type,
						"existing_value": ex_v,
						"suggested_value": merged,
						"reason": reason,
						"actions_summary": _actions_summary(ex),
					}
				)
				suggested_names.add(ex_name)
				break

	# Pass 2: proactive similarity match on description tokens + optional account overlap
	cand_desc = _single_val(cand_trigs, "description_contains")
	if cand_desc:
		cand_tokens = _extract_merge_tokens(cand_desc)
		cand_accts = _trigger_account_set(cand_trigs)
		fuzzy = []
		if cand_tokens:
			for ex in (existing_rules or []):
				ex_name = ex.get("name")
				if (exclude_name and ex_name == exclude_name) or ex_name in suggested_names:
					continue
				if not cint(ex.get("is_active", 1)):
					continue
				ex_trigs = ex.get("triggers") or []
				ex_desc = _single_val(ex_trigs, "description_contains")
				if not ex_desc:
					continue
				ex_tokens = _extract_merge_tokens(ex_desc)
				shared = sorted(cand_tokens & ex_tokens)
				if not shared:
					continue
				ex_accts = _trigger_account_set(ex_trigs)
				acct_overlap = bool(cand_accts and ex_accts and (cand_accts & ex_accts))
				if not acct_overlap and len(shared) < 2:
					continue
				merged = _merge_pipe_values(ex_desc, cand_desc)
				token_preview = ", ".join(shared[:4])
				reason = (
					f"Similar rule on same account ({token_preview}) — add to existing instead?"
					if acct_overlap
					else f"Similar description ({token_preview}) — add to existing instead?"
				)
				fuzzy.append((
					(1 if acct_overlap else 0, len(shared)),
					{
						"rule_name": ex_name,
						"title": ex.get("title") or "",
						"rule_group": ex.get("rule_group") or "",
						"is_active": cint(ex.get("is_active", 1)),
						"kind": "merge_suggestion",
						"merge_field": "description_contains",
						"existing_value": ex_desc,
						"suggested_value": merged,
						"reason": reason,
						"actions_summary": _actions_summary(ex),
					},
				))
		fuzzy.sort(key=lambda x: x[0], reverse=True)
		suggestions.extend(item for _, item in fuzzy[:3])

	return suggestions


def compute_all_rule_conflicts(rules):
	"""Returns {rule_name: [conflict_dicts]} for active rules only (ignores disabled rules)."""
	all_rules = list(rules or [])
	active_rules = [r for r in all_rules if int(r.get("is_active", 1) or 0) == 1]
	out = {}
	for r in all_rules:
		r_name = r.get("name")
		if int(r.get("is_active", 1) or 0) != 1:
			out[r_name] = []
		else:
			out[r_name] = find_rule_conflicts(r, active_rules, exclude_name=r_name)
	return out
