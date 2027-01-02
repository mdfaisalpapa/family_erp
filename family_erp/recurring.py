# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import calendar
import datetime
import frappe
from frappe.utils import add_days, add_months, add_years, cint, flt, getdate, today
from family_erp.utils.tags import apply_tags_to_doc


def _clamp_day(dt, day_of_month):
	if not day_of_month or cint(day_of_month) <= 0:
		return dt
	d = getdate(dt)
	max_day = calendar.monthrange(d.year, d.month)[1]
	return datetime.date(d.year, d.month, min(cint(day_of_month), max_day))


def advance_run_date(current_date, frequency, interval=1, day_of_month=None, anchor_day=None):
	d = getdate(current_date)
	step = max(cint(interval or 1), 1)
	eff_dom = cint(day_of_month) or cint(anchor_day) or None
	if frequency == "Daily":
		return add_days(d, step)
	if frequency == "Weekly":
		return add_days(d, 7 * step)
	if frequency == "Monthly":
		return _clamp_day(add_months(d, step), eff_dom)
	if frequency == "Yearly":
		return _clamp_day(add_years(d, step), eff_dom)
	frappe.throw(f"Unsupported recurring frequency: {frequency}")


def _apply_tags(je_name, tags_raw):
	apply_tags_to_doc("Journal Entry", je_name, tags_raw)


def _should_deactivate(rule, next_date):
	if rule.end_date and getdate(next_date) > getdate(rule.end_date):
		return True
	if cint(rule.max_occurrences) > 0 and cint(rule.repetitions_done) >= cint(rule.max_occurrences):
		return True
	return False


def preview_rule_schedule(rule, count=5):
	"""Dry-run simulator: computes upcoming dates and target transaction info without posting."""
	count = min(max(cint(count) or 5, 1), 12)
	dates = []
	cur = getdate(rule.next_run_date or rule.start_date or today())
	done = cint(rule.repetitions_done)
	max_occ = cint(rule.max_occurrences)
	interval = max(cint(rule.repeat_interval or 1), 1)
	dom = cint(rule.day_of_month) or None
	anchor_day = getdate(rule.start_date).day if rule.start_date else None

	for _ in range(count):
		if rule.end_date and cur > getdate(rule.end_date):
			break
		if max_occ > 0 and done >= max_occ:
			break
		dates.append(str(cur))
		done += 1
		cur = advance_run_date(cur, rule.frequency, interval=interval, day_of_month=dom, anchor_day=anchor_day)

	target_doctype = "Journal Entry"
	if rule.tx_type == "Family":
		target_doctype = "Family Transaction"
	elif rule.tx_type == "Expense" and rule.to_account:
		if frappe.db.get_value("Account", rule.to_account, "root_type") == "Expense":
			target_doctype = "Quick Expense"

	return {
		"rule": rule.name,
		"rule_name": rule.rule_name,
		"target_doctype": target_doctype,
		"tx_type": rule.tx_type,
		"amount": flt(rule.amount),
		"from_account": rule.from_account,
		"to_account": rule.to_account or "",
		"family_company": rule.family_company or "",
		"upcoming_dates": dates,
		"remaining_repetitions": (max_occ - cint(rule.repetitions_done)) if max_occ > 0 else None,
	}


def execute_recurring_rule(rule, posting_date=None):
	"""Creates and submits the target transaction for a Family Recurring Rule."""
	post_date = str(getdate(posting_date or rule.next_run_date or today()))
	amt = flt(rule.amount)
	description = (rule.description or rule.rule_name or "").strip()

	if rule.tx_type == "Family":
		ft = frappe.new_doc("Family Transaction")
		ft.posting_date = post_date
		ft.transaction_type = rule.family_tx_type or "Expense Paid on Behalf"
		ft.primary_company = rule.company
		ft.funding_account = rule.from_account
		ft.family_company = rule.family_company
		if rule.to_account:
			ft.counterparty_account = rule.to_account
		ft.amount = amt
		ft.description = description or rule.rule_name
		ft.flags.ignore_permissions = True
		ft.insert()
		ft.submit()
		_apply_tags(ft.primary_journal_entry, rule.tags)
		return "Family Transaction", ft.name

	to_root_type = frappe.db.get_value("Account", rule.to_account, "root_type")
	if rule.tx_type == "Expense" and to_root_type == "Expense":
		qe = frappe.new_doc("Quick Expense")
		qe.posting_date = post_date
		qe.company = rule.company
		qe.paid_from = rule.from_account
		qe.expense_account = rule.to_account
		qe.amount = amt
		qe.description = description or rule.to_account
		qe.flags.ignore_permissions = True
		qe.insert()
		qe.submit()
		_apply_tags(qe.journal_entry, rule.tags)
		return "Quick Expense", qe.name

	je = frappe.new_doc("Journal Entry")
	je.voucher_type = "Journal Entry"
	je.company = rule.company
	je.posting_date = post_date
	je.user_remark = description or f"{rule.tx_type}: {rule.from_account} -> {rule.to_account}"
	je.append(
		"accounts",
		{
			"account": rule.to_account,
			"debit_in_account_currency": amt,
			"credit_in_account_currency": 0,
		},
	)
	je.append(
		"accounts",
		{
			"account": rule.from_account,
			"debit_in_account_currency": 0,
			"credit_in_account_currency": amt,
		},
	)
	je.flags.ignore_permissions = True
	je.insert()
	je.submit()
	_apply_tags(je.name, rule.tags)
	return "Journal Entry", je.name


def _is_clearing_account(account_name):
	return "clearing" in (account_name or "").lower()


def _clearing_account_for_rule(rule):
	if getattr(rule, "tx_type", None) == "Family":
		return None
	if _is_clearing_account(getattr(rule, "to_account", None)):
		return rule.to_account
	if _is_clearing_account(getattr(rule, "from_account", None)):
		return rule.from_account
	return None


def _build_clearing_batch_accounts(rules, clearing_account):
	"""Return (is_balanced, je_accounts) collapsing balanced clearing-account rules into direct multi-line JE rows."""
	if len(rules) < 2:
		return False, []
	in_total = 0.0
	out_total = 0.0
	accounts = []
	for rule in rules:
		amt = flt(rule.amount)
		if amt <= 0 or getattr(rule, "tx_type", None) == "Family":
			return False, []
		if _is_clearing_account(rule.to_account) and _is_clearing_account(rule.from_account):
			return False, []
		desc = (rule.description or rule.rule_name or "").strip()
		if rule.to_account == clearing_account:
			in_total += amt
			accounts.append({
				"account": rule.from_account,
				"debit_in_account_currency": 0,
				"credit_in_account_currency": amt,
				"user_remark": desc or rule.rule_name,
			})
		elif rule.from_account == clearing_account:
			out_total += amt
			accounts.append({
				"account": rule.to_account,
				"debit_in_account_currency": amt,
				"credit_in_account_currency": 0,
				"user_remark": desc or rule.rule_name,
			})
		else:
			return False, []
	if in_total <= 0 or abs(in_total - out_total) >= 0.01:
		return False, []
	return True, accounts


def _execute_clearing_batch(rules, clearing_account, posting_date):
	"""Posts a balanced group of clearing-account recurring rules as a single multi-line Journal Entry."""
	ok, accounts = _build_clearing_batch_accounts(rules, clearing_account)
	if not ok:
		raise ValueError(f"Clearing batch for {clearing_account} on {posting_date} is not balanced.")
	post_date = str(getdate(posting_date))
	je = frappe.new_doc("Journal Entry")
	je.voucher_type = "Journal Entry"
	je.company = rules[0].company
	je.posting_date = post_date
	label = clearing_account.split(" - ")[0].strip()
	je.user_remark = f"{label} batch ({len(rules)} recurring rules): " + ", ".join(
		(r.rule_name or r.name) for r in rules
	)
	for row in accounts:
		je.append("accounts", row)
	je.flags.ignore_permissions = True
	je.insert()
	je.submit()
	merged_tags = ",".join(
		t.strip() for r in rules for t in str(r.tags or "").split(",") if t.strip()
	)
	if merged_tags:
		_apply_tags(je.name, merged_tags)
	return "Journal Entry", je.name


def _advance_rule_after_run(rule, created_doctype, created_name):
	anchor_day = getdate(rule.start_date).day if rule.start_date else None
	next_date = advance_run_date(
		rule.next_run_date,
		rule.frequency,
		interval=rule.repeat_interval,
		day_of_month=rule.day_of_month,
		anchor_day=anchor_day,
	)
	rule.last_run_date = rule.next_run_date
	rule.next_run_date = next_date
	rule.last_created_doctype = created_doctype
	rule.last_created_docname = created_name
	rule.repetitions_done = cint(rule.repetitions_done) + 1
	if _should_deactivate(rule, next_date):
		rule.is_active = 0
	rule.save(ignore_permissions=True)
	frappe.cache.delete_value(f"family_recurring_fail_count::{rule.name}")


def run_daily_recurring_transactions(target_date=None):
	"""Scheduler entry point: executes active Family Recurring Rules due on or before target_date.

	Multiple rules due on the same date for the same company that route through a shared clearing
	account (e.g. 'Salary Clearing - FH') and balance to zero are merged into a single multi-line
	Journal Entry instead of posting separate entries.
	"""
	import json

	run_date = getdate(target_date or today())
	due_rules = frappe.get_all(
		"Family Recurring Rule",
		filters={"is_active": 1, "next_run_date": ["<=", str(run_date)]},
		pluck="name",
		order_by="next_run_date asc, creation asc",
	)

	ready_rules = []
	for name in due_rules:
		locked = frappe.db.sql(
			"""SELECT name, is_active, next_run_date, last_run_date, last_created_doctype, last_created_docname
			   FROM `tabFamily Recurring Rule`
			   WHERE name = %s FOR UPDATE""",
			(name,),
			as_dict=True,
		)
		if not locked or not cint(locked[0].is_active):
			continue
		if not locked[0].next_run_date or getdate(locked[0].next_run_date) > run_date:
			continue

		rule = frappe.get_doc("Family Recurring Rule", name)
		if _should_deactivate(rule, rule.next_run_date):
			rule.is_active = 0
			rule.save(ignore_permissions=True)
			frappe.db.commit()
			continue

		anchor_day = getdate(rule.start_date).day if rule.start_date else None

		# Forecast-Only rules drive Cash Flow / Fund Flow without auto-posting duplicate JEs.
		# Fail closed if the forecast-only setting cannot be read/parsed so we never accidentally post a duplicate.
		try:
			fo_raw = frappe.db.get_default(f"family_forecast_only_rules::{rule.company}")
			if fo_raw is None or fo_raw == "":
				fo_set = set()
			elif isinstance(fo_raw, str):
				parsed_fo = json.loads(fo_raw)
				if not isinstance(parsed_fo, list):
					raise ValueError("family_forecast_only_rules is not a JSON list")
				fo_set = set(parsed_fo)
			else:
				raise ValueError("family_forecast_only_rules has unexpected type")
		except Exception:
			frappe.log_error(
				title=f"Family Recurring Rule {name} skipped (forecast-only read error)",
				message=frappe.get_traceback(),
			)
			frappe.db.rollback()
			continue

		if rule.name in fo_set:
			next_date = advance_run_date(
				rule.next_run_date,
				rule.frequency,
				interval=rule.repeat_interval,
				day_of_month=rule.day_of_month,
				anchor_day=anchor_day,
			)
			rule.last_run_date = rule.next_run_date
			rule.next_run_date = next_date
			rule.repetitions_done = cint(rule.repetitions_done) + 1
			if _should_deactivate(rule, next_date):
				rule.is_active = 0
			rule.save(ignore_permissions=True)
			frappe.db.commit()
			continue

		# Idempotency guard: avoid double-posting if this exact scheduled run date already executed
		if (
			rule.last_run_date
			and getdate(rule.last_run_date) == getdate(rule.next_run_date)
			and rule.last_created_doctype
			and rule.last_created_docname
			and frappe.db.exists(
				{
					"doctype": rule.last_created_doctype,
					"name": rule.last_created_docname,
					"docstatus": ["!=", 2],
				}
			)
		):
			frappe.logger("family_erp").warning(
				f"Skipping duplicate execution of recurring rule {name} for {rule.next_run_date}; advancing schedule."
			)
			next_date = advance_run_date(
				rule.next_run_date,
				rule.frequency,
				interval=rule.repeat_interval,
				day_of_month=rule.day_of_month,
				anchor_day=anchor_day,
			)
			rule.next_run_date = next_date
			if _should_deactivate(rule, next_date):
				rule.is_active = 0
			rule.save(ignore_permissions=True)
			frappe.db.commit()
			continue

		ready_rules.append(rule)

	# Group balanced clearing-account rules by (company, next_run_date, clearing_account)
	clearing_groups = {}
	single_rules = []
	for rule in ready_rules:
		clr_acct = _clearing_account_for_rule(rule)
		if clr_acct:
			key = (rule.company, str(getdate(rule.next_run_date)), clr_acct)
			clearing_groups.setdefault(key, []).append(rule)
		else:
			single_rules.append(rule)

	for (company, post_date, clr_acct), grp in clearing_groups.items():
		# Re-lock and re-validate each rule inside its own batch transaction
		fresh_grp = []
		for rule in grp:
			locked = frappe.db.sql(
				"""SELECT name, is_active, next_run_date, last_run_date
				   FROM `tabFamily Recurring Rule`
				   WHERE name = %s FOR UPDATE""",
				(rule.name,),
				as_dict=True,
			)
			if not locked or not cint(locked[0].is_active):
				continue
			if not locked[0].next_run_date or str(getdate(locked[0].next_run_date)) != post_date:
				continue
			fresh_grp.append(frappe.get_doc("Family Recurring Rule", rule.name))
		if not fresh_grp:
			frappe.db.rollback()
			continue
		balanced, _ = _build_clearing_batch_accounts(fresh_grp, clr_acct)
		if not balanced:
			frappe.db.rollback()
			single_rules.extend(fresh_grp)
			continue
		try:
			created_doctype, created_name = _execute_clearing_batch(fresh_grp, clr_acct, post_date)
			for rule in fresh_grp:
				_advance_rule_after_run(rule, created_doctype, created_name)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			for rule in fresh_grp:
				fail_key = f"family_recurring_fail_count::{rule.name}"
				fails = cint(frappe.cache.get_value(fail_key) or 0) + 1
				frappe.cache.set_value(fail_key, fails, expires_in_sec=86400 * 7)
			frappe.log_error(
				title=f"Clearing batch failed ({clr_acct}, {post_date})",
				message=frappe.get_traceback(),
			)

	for rule in single_rules:
		name = rule.name
		fail_key = f"family_recurring_fail_count::{name}"
		try:
			locked = frappe.db.sql(
				"""SELECT name, is_active, next_run_date, last_run_date, last_created_doctype, last_created_docname
				   FROM `tabFamily Recurring Rule`
				   WHERE name = %s FOR UPDATE""",
				(name,),
				as_dict=True,
			)
			if not locked or not cint(locked[0].is_active) or not locked[0].next_run_date or getdate(locked[0].next_run_date) > run_date:
				frappe.db.rollback()
				continue
			fresh_rule = frappe.get_doc("Family Recurring Rule", name)
			created_doctype, created_name = execute_recurring_rule(fresh_rule, posting_date=fresh_rule.next_run_date)
			_advance_rule_after_run(fresh_rule, created_doctype, created_name)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			fails = cint(frappe.cache.get_value(fail_key) or 0) + 1
			frappe.cache.set_value(fail_key, fails, expires_in_sec=86400 * 7)
			if fails >= 3:
				frappe.log_error(
					title=f"Family Recurring Rule {name} failed repeatedly ({fails}x)",
					message=frappe.get_traceback(),
				)
			else:
				frappe.log_error(
					title=f"Family Recurring Rule {name} failed",
					message=frappe.get_traceback(),
				)
