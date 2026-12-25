# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _
from frappe.utils import flt

from family_erp.api.portal_common import resolve_portal_company as _resolve_portal_company


def _list_valid_amazon_accounts(company, stream_label):
	"""Return live Amazon leaf accounts for `stream_label`, skipping reconciliation/initial balance accounts."""
	accts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "account_name": ["like", f"%{stream_label}%"]},
		fields=["name", "account_name"],
	)
	return sorted(
		[
			a
			for a in accts
			if not any(bad in (a.account_name or "").lower() for bad in ("reconciliation", "initial balance"))
		],
		key=lambda a: (a.account_name or "", a.name),
	)


def _pick_amazon_account(company, stream_label, holder=None, strict=False):
	"""Pick the live Amazon Pay / Amazon Voucher leaf account, skipping reconciliation/initial balance accounts.

	When `strict=True` and `holder` is non-empty, return None instead of falling back to another member's account.
	"""
	valid = _list_valid_amazon_accounts(company, stream_label)
	if not valid:
		return None
	h = str(holder or "").strip().lower()
	if h:
		exact_prefix = f"{stream_label.lower()} - {h}"
		for a in valid:
			if (a.account_name or "").strip().lower() == exact_prefix:
				return a.name
		for a in valid:
			if h in (a.account_name or "").strip().lower():
				return a.name
		if strict:
			return None
	return sorted(valid, key=lambda a: (len(a.account_name or ""), a.name))[0].name


@frappe.whitelist()
def get_amazon_last_tx_date(account_holder=None):
	"""Return the latest posting_date for the matching Amazon Pay account in the locked company."""
	company, _can_write = _resolve_portal_company()
	holder = str(account_holder or "").strip()
	available = [a.name for a in _list_valid_amazon_accounts(company, "Amazon Pay")]
	acct = _pick_amazon_account(company, "Amazon Pay", holder, strict=bool(holder))
	if not acct:
		return {
			"last_date": None,
			"account": None,
			"matched": False,
			"available_accounts": available,
		}

	last_date = frappe.db.get_value(
		"GL Entry",
		{"account": acct, "is_cancelled": 0},
		"posting_date",
		order_by="posting_date desc",
	)
	return {
		"last_date": str(last_date) if last_date else None,
		"account": acct,
		"matched": True,
		"available_accounts": available,
	}


@frappe.whitelist(methods=["POST"])
def ingest_amazon_pay_transactions(transactions, target_account=None, account_holder=None, live_balances=None):
	"""Stage scraped Amazon Pay transactions into an Email Statement Log for review."""
	from family_erp.tasks.email_statements import (
		_compute_row_hash,
		_duplicate_reason,
		_reparse_existing_staged_rows,
	)
	from family_erp.utils.rules_engine import evaluate_rules

	if isinstance(transactions, str):
		transactions = json.loads(transactions)
	if not isinstance(transactions, list) or not transactions:
		frappe.throw(_("transactions must be a non-empty list"))
	if isinstance(live_balances, str):
		try:
			live_balances = json.loads(live_balances)
		except Exception:
			live_balances = None
	if not isinstance(live_balances, dict):
		live_balances = {}

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission."), frappe.PermissionError)

	if target_account:
		target_company = frappe.db.get_value("Account", target_account, "company")
		if not target_company:
			frappe.throw(_("Target account '{0}' does not exist.").format(target_account), frappe.ValidationError)
		if target_company != company:
			frappe.throw(_("Target account belongs to another company."), frappe.PermissionError)

	holder = str(account_holder or "").strip()
	pay_account = target_account or _pick_amazon_account(company, "Amazon Pay", holder, strict=bool(holder))
	if not pay_account:
		avail = ", ".join(a.name for a in _list_valid_amazon_accounts(company, "Amazon Pay"))
		frappe.throw(
			_("No Amazon Pay account matched holder '{0}'. Available: {1}").format(holder or "(blank)", avail or "none"),
			frappe.ValidationError,
		)
	voucher_account = (
		_pick_amazon_account(company, "Amazon Voucher", holder, strict=bool(holder))
		or _pick_amazon_account(company, "Gift", holder, strict=bool(holder))
		or pay_account
	)

	streams = {"Amazon Pay": [], "Voucher": []}
	skipped = 0
	skipped_details = []
	seen_hashes = {}

	for idx, tx in enumerate(transactions, start=1):
		tx_date = str(tx.get("tx_date") or "").strip()
		amount = flt(tx.get("amount") or 0)
		narration = str(tx.get("narration") or "").strip()
		if not tx_date or amount <= 0 or not narration:
			skipped += 1
			skipped_details.append({"tx_date": tx_date, "amount": amount, "narration": narration, "reason": "Missing date/amount/narration"})
			continue

		tx_type = str(tx.get("tx_type") or "Expense").strip()
		if tx_type not in ("Expense", "Income", "Transfer"):
			tx_type = "Expense"

		mode = "Voucher" if str(tx.get("payment_mode") or "").strip().lower() == "voucher" else "Amazon Pay"
		row_target_account = voucher_account if mode == "Voucher" else pay_account

		item = {
			"tx_date": tx_date,
			"tx_type": tx_type,
			"amount": amount,
			"narration": narration,
			"reference_no": str(tx.get("reference_no") or "").strip(),
		}
		account_key = row_target_account or mode
		base_hash = _compute_row_hash(account_key, item, occurrence=1)
		occ = seen_hashes.get(base_hash, 0) + 1
		seen_hashes[base_hash] = occ
		row_hash = _compute_row_hash(account_key, item, occurrence=occ)

		dup_reason = _duplicate_reason(account_key, item, row_hash, occurrence=occ)
		if dup_reason:
			skipped += 1
			skipped_details.append({"tx_date": tx_date, "amount": amount, "narration": narration[:60], "reason": str(dup_reason)})
			continue

		matched_rule = None
		try:
			matched_rule = evaluate_rules(
				{
					"description": narration,
					"transaction_type": tx_type,
					"amount": amount,
					"source_account": row_target_account,
				},
				company=company,
			)
		except Exception:
			matched_rule = None

		matched_payload = (matched_rule or {}).get("payload") or {}
		counter_acct = (
			matched_payload.get("counter_account")
			or matched_payload.get("destination_account")
			or matched_payload.get("to_account")
			or ""
		)
		if counter_acct == row_target_account:
			counter_acct = matched_payload.get("source_account") or ""
		stage_status = "Pending"

		streams[mode].append(
			{
				"line_no": len(streams[mode]) + 1,
				"tx_date": tx_date,
				"tx_type": tx_type,
				"orig_tx_type": tx_type,
				"amount": amount,
				"narration": narration,
				"reference_no": item["reference_no"],
				"target_account": row_target_account,
				"suggested_account": counter_acct,
				"stage_status": stage_status,
				"row_hash": row_hash,
			}
		)

	total_added = sum(len(v) for v in streams.values())
	if not total_added:
		frappe.db.commit()
		return {"ok": True, "log_name": None, "added": 0, "skipped": skipped, "skipped_details": skipped_details}

	# Clear only previous unimported Amazon Tampermonkey logs for the exact target account(s) being replaced
	replace_accounts = [
		(voucher_account if mode == "Voucher" else pay_account)
		for mode, rows in streams.items()
		if rows and (voucher_account if mode == "Voucher" else pay_account)
	]
	if replace_accounts:
		old_logs = frappe.get_all(
			"Email Statement Log",
			filters={
				"company": company,
				"from_address": "tampermonkey@amazon.in",
				"target_account": ["in", replace_accounts],
				"status": ["!=", "Imported"],
				"rows_imported": 0,
			},
			pluck="name",
		)
		for old_name in old_logs:
			frappe.delete_doc("Email Statement Log", old_name, ignore_permissions=True)

	log_names = []
	holder_suffix = f" - {account_holder.strip()}" if (account_holder or "").strip() else ""
	for mode, rows in streams.items():
		if not rows:
			continue
		acct = voucher_account if mode == "Voucher" else pay_account
		log_doc = frappe.get_doc(
			{
				"doctype": "Email Statement Log",
				"message_id": f"amazon-{mode.lower().replace(' ', '-')}-{frappe.utils.now_datetime().strftime('%Y%m%d%H%M%S')}-{frappe.generate_hash(length=6)}",
				"received_on": frappe.utils.now_datetime(),
				"status": "Parsed",
				"from_address": "tampermonkey@amazon.in",
				"subject": f"Amazon {mode} Sync{holder_suffix} ({len(rows)} transactions)",
				"company": company,
				"target_account": acct,
				"rows_parsed": len(rows),
				"staged_rows": rows,
			}
		)
		log_doc.flags.ignore_permissions = True
		log_doc.insert()
		_reparse_existing_staged_rows(log_doc)
		log_names.append(log_doc.name)

		bal_val = live_balances.get("voucher_balance") if mode == "Voucher" else live_balances.get("pay_balance")
		if bal_val is not None:
			meta = {"live_balance": round(flt(bal_val), 2), "captured_on": str(frappe.utils.now_datetime())}
			if mode == "Voucher" and isinstance(live_balances.get("voucher_breakdown"), dict):
				meta["breakdown"] = live_balances["voucher_breakdown"]
			frappe.db.set_default(f"family_stmt_live_bal::{log_doc.name}", json.dumps(meta))

	frappe.db.commit()

	return {
		"ok": True,
		"log_name": log_names[0] if log_names else None,
		"log_names": log_names,
		"added": total_added,
		"skipped": skipped,
		"skipped_details": skipped_details,
	}
