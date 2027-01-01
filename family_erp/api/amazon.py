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
		filters={"company": company, "is_group": 0, "disabled": 0, "root_type": "Asset", "account_name": ["like", f"%{stream_label}%"]},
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


def _is_generic_amazon_narration(text):
	t = str(text or "").strip().lower()
	if not t:
		return True
	if any(tok in t for tok in ("[consumer:", "[ship to:", "[ref:")):
		return False
	return bool(
		t.endswith("paid on amazon")
		or t.startswith("amazon vouchers - added")
		or t.startswith("amazon pay balance - added")
	)


def _try_backfill_existing_amazon_row(company, target_account, tx_date, amount, new_ref, new_narration):
	"""Fill missing reference_no / enriched narration on a single unambiguous existing Amazon staged row.

	Returns True if any field was backfilled, False otherwise.
	"""
	clean_ref = str(new_ref or "").strip()
	clean_narr = str(new_narration or "").strip()
	has_rich_narr = any(tok in clean_narr.lower() for tok in ("[consumer:", "[ship to:", "[ref:"))
	if not clean_ref and not has_rich_narr:
		return False
	if not target_account or not tx_date or amount <= 0:
		return False

	candidates = frappe.db.sql(
		"""SELECT sr.name, sr.reference_no, sr.narration
		   FROM `tabStatement Staged Row` sr
		   INNER JOIN `tabEmail Statement Log` l ON l.name = sr.parent
		   WHERE l.company = %s
		     AND sr.target_account = %s
		     AND sr.tx_date = %s
		     AND ABS(sr.amount - %s) < 0.01
		   LIMIT 2""",
		(company, target_account, tx_date, flt(amount)),
		as_dict=True,
	)
	# Only backfill when there is a single unambiguous match
	if len(candidates) != 1:
		return False

	existing = candidates[0]
	updates = {}
	if clean_ref and not str(existing.get("reference_no") or "").strip():
		updates["reference_no"] = clean_ref
	if has_rich_narr and _is_generic_amazon_narration(existing.get("narration")):
		updates["narration"] = clean_narr[:250]
	if not updates:
		return False

	frappe.db.set_value("Statement Staged Row", existing.name, updates, update_modified=False)
	return True


def _amazon_ref_key(target_account, tx_type, reference_no, amount):
	ref = str(reference_no or "").strip().lower()
	if not ref or not target_account:
		return None
	return (str(target_account), str(tx_type or "").strip(), ref, round(flt(amount), 2))


def _has_existing_amazon_ref(company, target_account, tx_type, reference_no, amount):
	"""Return True if an existing staged row matches the unique Amazon transaction key
	`(company, target_account, tx_type, reference_no, amount)`."""
	ref = str(reference_no or "").strip()
	if not ref or not target_account:
		return False
	hit = frappe.db.sql(
		"""SELECT sr.name
		   FROM `tabStatement Staged Row` sr
		   INNER JOIN `tabEmail Statement Log` l ON l.name = sr.parent
		   WHERE l.company = %s
		     AND sr.target_account = %s
		     AND sr.tx_type = %s
		     AND LOWER(TRIM(sr.reference_no)) = %s
		     AND ABS(sr.amount - %s) < 0.01
		   LIMIT 1""",
		(company, target_account, str(tx_type or "").strip(), ref.lower(), flt(amount)),
	)
	return bool(hit)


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
		try:
			transactions = frappe.parse_json(transactions)
		except Exception:
			frappe.throw(_("Invalid JSON in transactions payload."), frappe.ValidationError)
	if not isinstance(transactions, list) or not transactions:
		frappe.throw(_("transactions must be a non-empty list"))
	if isinstance(live_balances, str):
		try:
			live_balances = frappe.parse_json(live_balances)
		except Exception:
			frappe.throw(_("Invalid JSON in live_balances payload."), frappe.ValidationError)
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
		or None
	)
	has_voucher_rows = any(
		str((tx or {}).get("payment_mode") or "").strip().lower() == "voucher"
		for tx in transactions
		if isinstance(tx, dict)
	)
	if has_voucher_rows and not voucher_account:
		frappe.throw(
			_("No Amazon Voucher / Gift account found for holder '{0}' in {1}. Create a dedicated voucher account before importing voucher rows.").format(
				holder or "(blank)", company
			),
			frappe.ValidationError,
		)

	streams = {"Amazon Pay": [], "Voucher": []}
	skipped = 0
	backfilled = 0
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

		dup_reason = (
			f"Duplicate Amazon transaction ID ({item['reference_no']})"
			if _has_existing_amazon_ref(company, row_target_account, tx_type, item["reference_no"], amount)
			else _duplicate_reason(account_key, item, row_hash, occurrence=occ, company=company)
		)
		if dup_reason:
			if _try_backfill_existing_amazon_row(
				company=company,
				target_account=row_target_account,
				tx_date=tx_date,
				amount=amount,
				new_ref=item["reference_no"],
				new_narration=narration,
			):
				backfilled += 1
			skipped += 1
			skipped_details.append({"tx_date": tx_date, "amount": amount, "narration": narration[:60], "reason": str(dup_reason)})
			continue

		matched_rule = None
		try:
			rule_input = {
				"description": narration,
				"transaction_type": tx_type,
				"amount": amount,
			}
			if tx_type == "Income":
				rule_input["destination_account"] = row_target_account
			else:
				rule_input["source_account"] = row_target_account
			matched_rule = evaluate_rules(rule_input, company=company)
		except Exception as exc:
			frappe.logger("family_erp").warning(
				f"Amazon rule evaluation failed for '{narration[:60]}' ({company}): {exc}"
			)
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
		return {
			"ok": True,
			"log_name": None,
			"log_names": [],
			"added": 0,
			"skipped": skipped,
			"backfilled": backfilled,
			"skipped_details": skipped_details,
		}

	# Deduplicate/merge against existing Amazon Tampermonkey staged rows by row_hash
	# instead of deleting prior unimported logs (preserving user edits/categorizations/skips).
	target_accounts = [
		(voucher_account if mode == "Voucher" else pay_account)
		for mode, rows in streams.items()
		if rows and (voucher_account if mode == "Voucher" else pay_account)
	]
	existing_hashes = set()
	existing_ref_keys = set()
	if target_accounts:
		existing_rows = frappe.db.sql(
			"""SELECT sr.row_hash, sr.target_account, sr.tx_type, sr.reference_no, sr.amount
			   FROM `tabStatement Staged Row` sr
			   INNER JOIN `tabEmail Statement Log` l ON l.name = sr.parent
			   WHERE l.company = %s
			     AND l.from_address = 'tampermonkey@amazon.in'
			     AND l.target_account IN %s""",
			(company, tuple(target_accounts)),
			as_dict=True,
		)
		for er in existing_rows:
			if er.row_hash:
				existing_hashes.add(er.row_hash)
			rk = _amazon_ref_key(er.target_account, er.tx_type, er.reference_no, er.amount)
			if rk:
				existing_ref_keys.add(rk)

	deduped_streams = {"Amazon Pay": [], "Voucher": []}
	for mode, rows in streams.items():
		for r in rows:
			rh = r.get("row_hash")
			rk = _amazon_ref_key(r.get("target_account"), r.get("tx_type"), r.get("reference_no"), r.get("amount"))
			if (rk and rk in existing_ref_keys) or (rh and rh in existing_hashes):
				if _try_backfill_existing_amazon_row(
					company=company,
					target_account=r.get("target_account"),
					tx_date=r.get("tx_date"),
					amount=r.get("amount"),
					new_ref=r.get("reference_no"),
					new_narration=r.get("narration"),
				):
					backfilled += 1
				skipped += 1
				skipped_details.append({
					"tx_date": r.get("tx_date", ""),
					"amount": r.get("amount", 0),
					"narration": (r.get("narration") or "")[:60],
					"reason": "Already staged in prior Amazon sync",
				})
				continue
			r["line_no"] = len(deduped_streams[mode]) + 1
			deduped_streams[mode].append(r)
			if rh:
				existing_hashes.add(rh)
			if rk:
				existing_ref_keys.add(rk)
	streams = deduped_streams
	total_added = sum(len(v) for v in streams.values())
	if not total_added:
		frappe.db.commit()
		return {
			"ok": True,
			"log_name": None,
			"log_names": [],
			"added": 0,
			"skipped": skipped,
			"backfilled": backfilled,
			"skipped_details": skipped_details,
		}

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
		if bal_val is not None and str(bal_val).strip() != "":
			meta = {"live_balance": round(flt(bal_val), 2), "captured_on": str(frappe.utils.now_datetime())}
			if mode == "Voucher" and isinstance(live_balances.get("voucher_breakdown"), dict):
				meta["breakdown"] = live_balances["voucher_breakdown"]
			frappe.db.set_default(f"family_stmt_live_bal::{log_doc.name}", json.dumps(meta))

	frappe.db.commit()

	auto_import_results = []
	auto_import_error = ""
	try:
		from family_erp.tasks.email_statements import run_hybrid_auto_import

		for ln in log_names:
			sp = f"amz_ai_{frappe.generate_hash(length=6)}"
			frappe.db.savepoint(sp)
			try:
				auto_import_results.append(run_hybrid_auto_import(company, log_name=ln))
			except Exception as exc:
				frappe.db.rollback(save_point=sp)
				auto_import_error = str(exc)
				frappe.log_error(frappe.get_traceback(), f"Amazon sync Hybrid Auto-Import failed ({ln})")
		if auto_import_results:
			frappe.db.commit()
	except Exception as exc:
		frappe.db.rollback()
		auto_import_error = str(exc)
		frappe.log_error(frappe.get_traceback(), "Amazon sync Hybrid Auto-Import failed")

	resp = {
		"ok": True,
		"log_name": log_names[0] if log_names else None,
		"log_names": log_names,
		"added": total_added,
		"skipped": skipped,
		"backfilled": backfilled,
		"skipped_details": skipped_details,
		"auto_import": auto_import_results,
	}
	if auto_import_error:
		resp["auto_import_error"] = auto_import_error
	return resp
