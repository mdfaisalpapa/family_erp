import csv
import datetime
import fnmatch
import hashlib
import io
import re
import frappe
from frappe.desk.doctype.tag.tag import DocTags
from frappe.utils import flt, getdate
from family_erp.utils.rules_engine import evaluate_rules


DATE_FORMATS = {
    "DD/MM/YYYY": "%d/%m/%Y",
    "MM/DD/YYYY": "%m/%d/%Y",
    "YYYY-MM-DD": "%Y-%m-%d",
}


INBOX_PREFIX = "Statement Inbox - "


def get_company_inbox_name(company):
    return f"{INBOX_PREFIX}{company}"


def _extract_bare_email(raw):
    val = (raw or "").strip()
    m = re.search(r"<([^>]+)>", val)
    return (m.group(1) if m else val).strip().lower()


def _get_company_forwarders(company):
    if not company:
        return []
    rows = frappe.get_all(
        "Statement Forwarder",
        filters={"parent": "Family Accounting Settings", "parenttype": "Family Accounting Settings", "company": company},
        pluck="email",
    )
    out = []
    for r in (rows or []):
        val = r.get("email") if isinstance(r, dict) else r
        clean = (val or "").strip().lower()
        if clean:
            out.append(clean)
    return out


def _resolve_company_inboxes(company=None):
    """Return list of (company, email_account_name) pairs to poll."""
    pairs = []
    seen = set()
    primary = frappe.db.get_single_value("Family Accounting Settings", "primary_company")
    if company:
        inbox = get_company_inbox_name(company)
        if frappe.db.exists("Email Account", {"name": inbox, "enable_incoming": 1}):
            pairs.append((company, inbox))
            seen.add(inbox)
        if primary == company:
            fallback = frappe.db.get_single_value("Family Accounting Settings", "statement_email_account")
            if fallback and fallback not in seen and frappe.db.exists("Email Account", {"name": fallback, "enable_incoming": 1}):
                pairs.append((company, fallback))
                seen.add(fallback)
        return pairs

    for ea in frappe.get_all("Email Account", filters={"enable_incoming": 1, "name": ["like", f"{INBOX_PREFIX}%"]}, pluck="name"):
        comp = ea[len(INBOX_PREFIX):].strip()
        if comp and ea not in seen:
            pairs.append((comp, ea))
            seen.add(ea)

    if primary:
        fallback = frappe.db.get_single_value("Family Accounting Settings", "statement_email_account")
        if fallback and fallback not in seen and frappe.db.exists("Email Account", {"name": fallback, "enable_incoming": 1}):
            pairs.append((primary, fallback))
    return pairs


def poll_and_import_statements(company=None):
    rule_filters = {"enabled": 1}
    if company:
        rule_filters["company"] = company
    all_rules = frappe.get_all(
        "Statement Email Rule",
        filters=rule_filters,
        fields=[
            "name", "priority", "company", "target_account",
            "from_pattern", "subject_pattern", "filename_pattern",
            "parser_key", "date_format", "debit_tx_type", "credit_tx_type",
            "default_counter_account", "auto_import"
        ],
        order_by="priority asc, name asc"
    )
    if not all_rules:
        return 0

    inboxes = _resolve_company_inboxes(company=company)
    if not inboxes:
        return 0

    processed = 0
    warned_no_forwarders = set()
    for inbox_company, email_account in inboxes:
        rules = [r for r in all_rules if not inbox_company or r.get("company") == inbox_company]
        if not rules:
            continue
        forwarders = _get_company_forwarders(inbox_company)
        if not forwarders and inbox_company not in warned_no_forwarders:
            warned_no_forwarders.add(inbox_company)
            frappe.log_error(
                title=f"Statement poll warning: {inbox_company}",
                message=f"No forwarders configured for company {inbox_company}; running in permissive mode.",
            )
        for idx, msg in enumerate(_fetch_unread_statement_messages(email_account=email_account), start=1):
            mid = (msg.get("message_id") or "").strip()
            if not mid or frappe.db.exists("Email Statement Log", {"message_id": mid}):
                continue

            sp_name = f"poll_stmt_msg_{idx}"
            try:
                frappe.db.savepoint(sp_name)
                outer_email = _extract_bare_email(msg.get("from_address"))
                sender_trusted = (not forwarders) or (outer_email in forwarders)
                if not sender_trusted:
                    matched = None
                else:
                    matched = _match_rule(rules, msg)
                log_doc = frappe.get_doc({
                    "doctype": "Email Statement Log",
                    "message_id": mid,
                    "received_on": msg.get("received_on"),
                    "from_address": (msg.get("from_address") or "").strip(),
                    "subject": (msg.get("subject") or "").strip(),
                    "statement_rule": matched["name"] if matched else None,
                    "company": matched["company"] if matched else inbox_company,
                    "target_account": matched["target_account"] if matched else None,
                    "status": "Fetched" if matched else "Unmatched",
                    "error_log": "" if sender_trusted else "Sender not trusted",
                })

                att = _pick_matching_attachment(msg.get("attachments") or [], matched)
                if att:
                    fdoc = _save_private_attachment(att["filename"], att["content"])
                    log_doc.attachment_file = fdoc.file_url
                    log_doc.file_hash = hashlib.sha256(att["content"]).hexdigest()

                log_doc.insert(ignore_permissions=True)
                if matched and log_doc.attachment_file:
                    parse_statement_log(log_doc.name)
                processed += 1
            except Exception as exc:
                frappe.db.rollback(save_point=sp_name)
                frappe.log_error(
                    title=f"Statement poll failed: {mid[:80]}",
                    message=f"{exc}\n{frappe.get_traceback()}"
                )
                continue
    return processed


def _mark_contra_staged_rows(staged_rows):
    """Pair same-reference, same-amount Expense + Income rows as contra/cancelled and mark both Skipped."""
    buckets = {}
    for row in staged_rows or []:
        if row.stage_status in ("Imported", "Duplicate"):
            continue
        ref_no = (row.reference_no or "").strip()
        if not ref_no:
            continue
        t_type = row.orig_tx_type or row.tx_type
        if t_type not in ("Expense", "Income"):
            continue
        key = (ref_no, round(abs(flt(row.amount)), 2))
        buckets.setdefault(key, {"Expense": [], "Income": []})[t_type].append(row)

    for (ref_no, _amt), sides in buckets.items():
        for exp_row, inc_row in zip(sides["Expense"], sides["Income"]):
            note = f"Contra / cancelled order (Ref: {ref_no})"
            exp_row.stage_status = "Skipped"
            exp_row.notes = note
            inc_row.stage_status = "Skipped"
            inc_row.notes = note


def _reparse_existing_staged_rows(log_doc):
    """Re-evaluate automation rules on already-staged rows (e.g. API/Tampermonkey logs)."""
    for row in log_doc.staged_rows or []:
        if row.stage_status in ("Imported", "Duplicate"):
            continue
        row_target = row.target_account or log_doc.target_account
        tx_type = row.orig_tx_type or row.tx_type
        suggested = row.suggested_account or ""
        desc = (row.narration or "").strip()
        ref_no = (row.reference_no or "").strip()
        if ref_no:
            desc = f"{desc} [Ref: {ref_no}]" if desc else f"Ref: {ref_no}"
        payload = {
            "transaction_type": tx_type,
            "description": desc,
            "amount": flt(row.amount),
            "source_account": row_target if tx_type in ("Expense", "Transfer") else suggested,
            "destination_account": suggested if tx_type == "Expense" else (row_target if tx_type == "Income" else suggested),
            "notes": desc,
            "tags": [],
        }
        rule_res = evaluate_rules(payload, company=log_doc.company)
        mut = rule_res.get("payload") or payload
        if rule_res.get("skipped"):
            row.stage_status = "Skipped"
            matched_titles = ", ".join(
                r.get("title") or r.get("rule_name") or ""
                for r in (rule_res.get("matched_rules") or [])
            )
            row.notes = f"Skipped by rule: {matched_titles}" if matched_titles else "Skipped by rule"
        else:
            row.stage_status = "Pending"
            tx_type = mut.get("transaction_type") or tx_type
            if tx_type == "Income":
                suggested = mut.get("source_account") or suggested
            elif tx_type == "Transfer":
                src = mut.get("source_account") or ""
                dst = mut.get("destination_account") or ""
                suggested = (src if dst == row_target else dst) or suggested
            else:
                suggested = mut.get("destination_account") or suggested
            row.tx_type = tx_type
            row.suggested_account = suggested
            matched_titles = ", ".join(
                r.get("title") or r.get("rule_name") or ""
                for r in (rule_res.get("matched_rules") or [])
            )
            row.notes = f"Rule: {matched_titles}" if matched_titles else ""
    _mark_contra_staged_rows(log_doc.staged_rows)
    log_doc.rows_parsed = len(log_doc.staged_rows)
    log_doc.rows_skipped = sum(1 for r in log_doc.staged_rows if r.stage_status in ("Duplicate", "Skipped"))
    log_doc.status = "Parsed"
    log_doc.save(ignore_permissions=True)


def parse_statement_log(log_name):
    log_doc = frappe.get_doc("Email Statement Log", log_name)
    if not log_doc.statement_rule or not log_doc.attachment_file:
        if log_doc.staged_rows:
            _reparse_existing_staged_rows(log_doc)
        return
    rule = frappe.get_doc("Statement Email Rule", log_doc.statement_rule)
    try:
        parse_meta = {}
        raw_rows = _extract_rows_from_file(log_doc.attachment_file, rule, meta=parse_meta)
        if hasattr(log_doc, "detected_accounts"):
            log_doc.detected_accounts = ", ".join(parse_meta.get("detected_suffixes") or [])
        log_doc.set("staged_rows", [])
        seen_counts = {}
        prior_debits = []
        for idx, item in enumerate(raw_rows, start=1):
            row_target = item.get("target_account") or log_doc.target_account
            base_rh = _compute_row_hash(row_target, item, occurrence=1)
            occ = seen_counts.get(base_rh, 0) + 1
            seen_counts[base_rh] = occ
            rh = _compute_row_hash(row_target, item, occurrence=occ)
            dup_reason = _duplicate_reason(row_target, item, rh, exclude_log=log_doc.name, occurrence=occ)
            dup = bool(dup_reason)
            orig_tx_type = item["tx_type"]
            tx_type = orig_tx_type
            suggested = item.get("suggested_account") or rule.default_counter_account
            stage_status = "Duplicate" if dup else "Pending"
            notes = dup_reason or ""
            if not dup:
                desc = (item.get("narration") or "").strip()
                ref_no = (item.get("reference_no") or "").strip()
                if ref_no:
                    desc = f"{desc} [Ref: {ref_no}]" if desc else f"Ref: {ref_no}"
                payload = {
                    "transaction_type": tx_type,
                    "description": desc,
                    "amount": flt(item["amount"]),
                    "source_account": row_target if tx_type in ("Expense", "Transfer") else (suggested or ""),
                    "destination_account": (suggested or "") if tx_type == "Expense" else (row_target if tx_type == "Income" else (suggested or "")),
                    "notes": desc,
                    "tags": [],
                }
                rule_res = evaluate_rules(payload, company=log_doc.company)
                mut = rule_res.get("payload") or payload
                if rule_res.get("skipped"):
                    stage_status = "Skipped"
                    matched_titles = ", ".join(r.get("title") or r.get("rule_name") or "" for r in (rule_res.get("matched_rules") or []))
                    notes = f"Skipped by rule: {matched_titles}" if matched_titles else "Skipped by rule"
                else:
                    tx_type = mut.get("transaction_type") or tx_type
                    if tx_type == "Income":
                        suggested = mut.get("source_account") or suggested
                    elif tx_type == "Transfer":
                        src = mut.get("source_account") or ""
                        dst = mut.get("destination_account") or ""
                        suggested = (src if dst == row_target else dst) or suggested
                    else:
                        suggested = mut.get("destination_account") or suggested
                    matched_titles = ", ".join(r.get("title") or r.get("rule_name") or "" for r in (rule_res.get("matched_rules") or []))
                    if matched_titles:
                        notes = f"Rule: {matched_titles}"
            fam_company = ""
            fam_tx_type = ""
            fam_map = _resolve_family_mapping_for_account(log_doc.company, suggested)
            norm_narr = _normalize_refund_narration(item.get("narration"))
            cur_date = getdate(item.get("tx_date"))
            cur_amt = abs(flt(item.get("amount")))
            is_credit_side = (orig_tx_type == "Income") or (flt(item.get("amount")) < 0)
            if not fam_map and is_credit_side and norm_narr and not _is_non_refund_credit(item.get("narration"), orig_tx_type, item.get("amount")):
                candidates = [
                    d for d in prior_debits
                    if d["norm_narr"] == norm_narr and d["tx_date"] <= cur_date
                ]
                if candidates:
                    candidates.sort(key=lambda d: (1 if abs(d["amount"] - cur_amt) < 0.01 else 0, d["tx_date"], d["idx"]))
                    best = candidates[-1]
                    if best.get("fam_map"):
                        fam_map = best["fam_map"]
                        fam_company = best["fam_company"]
                        tx_type = "Family"
                        fam_tx_type = "Refund on Behalf"
                        suggested = best["suggested"]
                    elif best.get("suggested") and best.get("was_expense"):
                        suggested = best["suggested"]
                        tx_type = "Income"
            if fam_map:
                orig_dir = tx_type
                tx_type = "Family"
                fam_company = fam_map.family_company
                if not fam_tx_type:
                    fam_tx_type = "Settlement Received" if orig_dir == "Income" else ("Refund on Behalf" if float(item.get("amount") or 0) < 0 else "Expense Paid on Behalf")
            if not is_credit_side and norm_narr and suggested:
                prior_debits.append({
                    "idx": idx,
                    "norm_narr": norm_narr,
                    "tx_date": cur_date,
                    "amount": cur_amt,
                    "suggested": suggested,
                    "fam_map": fam_map,
                    "fam_company": fam_company,
                    "was_expense": (orig_tx_type == "Expense" and not fam_map),
                })
            log_doc.append("staged_rows", {
                "line_no": idx,
                "tx_date": item["tx_date"],
                "value_date": item.get("value_date"),
                "tx_type": tx_type,
                "orig_tx_type": orig_tx_type,
                "amount": item["amount"],
                "narration": item["narration"],
                "reference_no": item.get("reference_no"),
                "balance_after": item.get("balance_after"),
                "target_account": row_target,
                "suggested_account": suggested,
                "family_company": fam_company,
                "family_tx_type": fam_tx_type or "Expense Paid on Behalf",
                "stage_status": stage_status,
                "row_hash": rh,
                "notes": notes
            })
        _mark_contra_staged_rows(log_doc.staged_rows)
        log_doc.rows_parsed = len(log_doc.staged_rows)
        log_doc.rows_skipped = sum(1 for r in log_doc.staged_rows if r.stage_status in ("Duplicate", "Skipped"))
        log_doc.status = "Parsed"
        log_doc.save(ignore_permissions=True)
        if rule.auto_import:
            import_staged_rows(log_doc.name)
    except Exception as exc:
        log_doc.reload()
        log_doc.status = "Failed"
        log_doc.error_log = frappe.get_traceback()
        log_doc.save(ignore_permissions=True)
        frappe.log_error(title=f"Statement parse failed: {log_name}", message=str(exc))


def import_staged_rows(log_name):
    log_doc = frappe.get_doc("Email Statement Log", log_name)
    imported = 0
    errors = 0
    error_messages = []
    for idx, row in enumerate(log_doc.staged_rows, start=1):
        if row.stage_status not in ("Pending", "Error"):
            continue
        sp_name = f"import_staged_row_{idx}"
        try:
            frappe.db.savepoint(sp_name)
            ref_doctype, ref_name = _create_ledger_entry_for_row(log_doc, row)
            if ref_doctype == "Skipped":
                row.stage_status = "Skipped"
                row.notes = ref_name or "Skipped by rule"
                row.db_set({"stage_status": row.stage_status, "notes": row.notes}, update_modified=False)
                continue
            if ref_doctype == "Unmatched":
                row.notes = ref_name or "No counter account resolved"
                row.db_set({"notes": row.notes}, update_modified=False)
                continue
            row.stage_status = "Imported"
            row.imported_reference = f"{ref_doctype}: {ref_name}"
            row.notes = ""
            row.db_set(
                {
                    "stage_status": row.stage_status,
                    "imported_reference": row.imported_reference,
                    "notes": row.notes,
                },
                update_modified=False,
            )
            imported += 1
        except Exception as exc:
            frappe.db.rollback(save_point=sp_name)
            row.stage_status = "Error"
            row.notes = str(exc)[:500]
            row.db_set({"stage_status": row.stage_status, "notes": row.notes}, update_modified=False)
            errors += 1
            clean_err = " ".join(_strip_html(str(exc)).split())[:200]
            if clean_err and clean_err not in error_messages and len(error_messages) < 5:
                error_messages.append(clean_err)
            frappe.log_error(
                title=f"Statement row import failed: {log_name} row {idx}",
                message=f"{exc}\n{frappe.get_traceback()}",
            )
            continue

    total_imported = sum(1 for r in log_doc.staged_rows if r.stage_status == "Imported")
    total_skipped = sum(1 for r in log_doc.staged_rows if r.stage_status in ("Duplicate", "Skipped"))
    has_pending = any(r.stage_status == "Pending" for r in log_doc.staged_rows)
    has_error = any(r.stage_status == "Error" for r in log_doc.staged_rows)

    log_doc.rows_imported = total_imported
    log_doc.rows_skipped = total_skipped
    if total_imported and (has_pending or has_error):
        log_doc.status = "Partial"
    elif total_imported:
        log_doc.status = "Imported"
    elif has_error:
        log_doc.status = "Failed"
    log_doc.save(ignore_permissions=True)
    return {
        "imported": imported,
        "skipped": total_skipped,
        "errors": errors,
        "error_messages": error_messages,
    }


def _strip_html(html_text):
    if not html_text:
        return ""
    text = re.sub(r"<(br|p|div|tr|li)[^>]*>", "\n", html_text, flags=re.IGNORECASE)
    text = re.sub(r"</?[a-zA-Z][a-zA-Z0-9:-]*(?:\s+[^>]*)?/?>", " ", text)
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&nbsp;", " ").replace("&amp;", "&")
    return text


def retry_error_rows(log_name):
    log_doc = frappe.get_doc("Email Statement Log", log_name)
    for row in (log_doc.staged_rows or []):
        if row.stage_status == "Error":
            row.stage_status = "Pending"
            row.notes = ""
            dup = _staged_duplicate_reason(row.row_hash, exclude_log=log_name)
            if not dup and row.reference_no:
                dup = _ref_duplicate_reason(
                    getattr(row, "target_account", None) or log_doc.target_account,
                    row.reference_no,
                    getattr(row, "orig_tx_type", None) or row.tx_type,
                    row.amount,
                    exclude_log=log_name,
                )
            if dup:
                row.stage_status = "Duplicate"
                row.notes = dup
    log_doc.flags.ignore_permissions = True
    log_doc.save(ignore_permissions=True)
    return import_staged_rows(log_name)


def _extract_forwarded_senders(body):
    """Extract original sender email addresses from forwarded email headers (Gmail, Outlook, Apple Mail)."""
    if not body:
        return []
    plain = _strip_html(body)
    candidates = []
    # Match lines like 'From: HDFC Bank <alerts@hdfcbank.net>' or 'From: statements@icicibank.com'
    for m in re.finditer(r"(?im)^\s*(?:>+\s*)?from\s*:\s*(.+)$", plain):
        line = m.group(1).strip()
        for email_match in re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", line):
            addr = email_match.lower()
            if addr not in candidates:
                candidates.append(addr)
    return candidates


def _extract_forwarded_date(body):
    """Extract original received/sent datetime from forwarded email headers as 'YYYY-MM-DD HH:MM:SS' or None."""
    if not body:
        return None
    from datetime import datetime
    from email.utils import parsedate_to_datetime

    plain = _strip_html(body).replace("\u202f", " ").replace("\u00a0", " ").replace("\r", "")
    formats = (
        "%a, %d %b %Y %H:%M",
        "%a, %d %b %Y %H:%M:%S",
        "%a, %d %b %Y %I:%M %p",
        "%a, %d %b %Y %I:%M:%S %p",
        "%a, %b %d, %Y %I:%M %p",
        "%a, %b %d, %Y %I:%M:%S %p",
        "%a, %b %d, %Y, %I:%M %p",
        "%a, %b %d, %Y %H:%M",
        "%d %b %Y %H:%M",
        "%d %b %Y %I:%M %p",
        "%A, %B %d, %Y %I:%M %p",
        "%A, %B %d, %Y %H:%M",
        "%A, %d %B %Y %I:%M %p",
        "%A, %d %B %Y %H:%M",
        "%B %d, %Y %I:%M %p",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
    )
    for m in re.finditer(r"(?im)^\s*(?:>+\s*)?(?:date|sent)\s*:\s*(.+)$", plain):
        raw = m.group(1).strip()
        if not raw:
            continue
        cleaned = re.sub(r"\bSept\b", "Sep", raw, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+at\s+", " ", cleaned, flags=re.IGNORECASE)
        try:
            dt = parsedate_to_datetime(cleaned)
            if dt is not None:
                return dt.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            pass
        for fmt in formats:
            try:
                return datetime.strptime(cleaned, fmt).strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
    return None


def _normalize_subject(subject):
    """Strip leading Fwd:/FW:/Re: prefixes for rule matching."""
    if not subject:
        return ""
    return re.sub(r"^(?:\s*(?:fwd|fw|re)\s*:\s*)+", "", subject, flags=re.IGNORECASE).strip()


def _sender_matches_pattern(sender, fp):
    s = _extract_bare_email(sender)
    if not s or not fp:
        return False
    if s == fp:
        return True
    if any(ch in fp for ch in ("*", "?", "[")):
        return fnmatch.fnmatchcase(s, fp)
    if "@" not in fp:
        return s.endswith("@" + fp) or s.endswith("." + fp)
    return False


def _match_rule(rules, msg):
    outer_sender = _extract_bare_email(msg.get("from_address"))
    forwarded_senders = _extract_forwarded_senders(msg.get("body") or "")
    senders = [s for s in [outer_sender] + forwarded_senders if s]
    raw_subject = (msg.get("subject") or "").strip()
    norm_subject = _normalize_subject(raw_subject)
    subjects = [s for s in (raw_subject, norm_subject) if s] or [""]
    attachments = msg.get("attachments") or []

    for rule in rules:
        fp = (rule.get("from_pattern") or "").strip().lower()
        if fp and not any(_sender_matches_pattern(s, fp) for s in senders):
            continue
        sp = (rule.get("subject_pattern") or "").strip()
        if sp:
            matched_subj = False
            for subj in subjects:
                try:
                    if re.search(sp, subj, re.IGNORECASE):
                        matched_subj = True
                        break
                except re.error:
                    pass
                if sp.lower() in subj.lower() or fnmatch.fnmatchcase(subj.lower(), sp.lower()):
                    matched_subj = True
                    break
            if not matched_subj:
                continue
        if attachments and rule.get("filename_pattern"):
            pats = [p.strip() for p in rule["filename_pattern"].split(",") if p.strip()]
            if not any(fnmatch.fnmatchcase((a.get("filename") or "").lower(), p.lower()) for a in attachments for p in pats):
                continue
        return rule
    return None


def _pick_matching_attachment(attachments, rule):
    if not attachments:
        return None
    if not rule or not rule.get("filename_pattern"):
        stmt_exts = (".pdf", ".csv", ".xlsx", ".xls")
        for att in attachments:
            fn = (att.get("filename") or "").lower()
            if fn.endswith(stmt_exts):
                return att
        return attachments[0]
    pats = [p.strip().lower() for p in rule["filename_pattern"].split(",") if p.strip()]
    for att in attachments:
        fn = (att.get("filename") or "").lower()
        if any(fnmatch.fnmatchcase(fn, p) for p in pats):
            return att
    return None


def _save_private_attachment(filename, content):
    return frappe.get_doc({
        "doctype": "File",
        "file_name": filename,
        "content": content,
        "is_private": 1
    }).save(ignore_permissions=True)


def _normalize_refund_narration(text):
    import re
    s = str(text or "").strip().upper()
    s = re.sub(r"^(?:PTM\*|UPI/|IMPS/|NEFT-|RTGS-|POS\s+)", "", s)
    s = re.sub(r"\s+(?:GURGAON|BENGALURU|BANGALORE|CHENNAI|MUMBAI|DELHI|HYDERABAD|PUNE)\s+IN$", "", s)
    s = re.sub(r"\s+IN$", "", s)
    s = re.sub(r"[^A-Z0-9]+", " ", s).strip()
    return re.sub(r"\s+", " ", s)


def _is_non_refund_credit(narration, tx_type, amount):
    upper = str(narration or "").strip().upper()
    if any(k in upper for k in ("PAYMENT RECEIVED", "CASHBACK", "CARD CASHBACK", "AUTO DEBIT", "INTEREST")):
        return True
    return tx_type == "Income" or flt(amount) < 0


def _compute_row_hash(account, item, occurrence=1):
    raw_narr = (item.get("narration") or "").strip().lower()
    norm_narr = " ".join(raw_narr.split())
    tx_dt = item.get("tx_date")
    tx_tp = item.get("tx_type")
    amt = flt(item.get("amount") or 0)
    payload = f"{account}|{tx_dt}|{tx_tp}|{amt:.2f}|{norm_narr}"
    if occurrence and occurrence > 1:
        payload = f"{payload}|#{occurrence}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _staged_duplicate_reason(row_hash, exclude_log=None):
    staged_filters = {"row_hash": row_hash, "stage_status": ["in", ["Pending", "Imported"]]}
    if exclude_log:
        staged_filters["parent"] = ["!=", exclude_log]
    existing = frappe.get_all(
        "Statement Staged Row",
        filters=staged_filters,
        limit=1,
    )
    if existing:
        return "Duplicate row"
    return ""


def _ref_duplicate_reason(account, ref_no, tx_type, amount, exclude_log=None, occurrence=1):
    """Check if another staged row or submitted Journal Entry already matches (account, ref_no, direction, amount)."""
    clean_ref = (ref_no or "").strip()
    amt = round(flt(amount or 0), 2)
    if not clean_ref or not account or amt <= 0:
        return ""

    # 1. Check other Email Statement Logs' staged rows
    params = [clean_ref, account, amt]
    excl_sql = ""
    if exclude_log:
        excl_sql = "AND parent != %s"
        params.append(exclude_log)
    dir_sql = ""
    if tx_type in ("Expense", "Income"):
        dir_sql = "AND COALESCE(NULLIF(orig_tx_type, ''), tx_type) = %s"
        params.append(tx_type)
    staged_count = frappe.db.sql(
        f"""SELECT COUNT(*) FROM `tabStatement Staged Row`
            WHERE reference_no = %s
              AND target_account = %s
              AND stage_status IN ('Pending', 'Imported')
              AND ABS(amount - %s) < 0.01
              {excl_sql}
              {dir_sql}""",
        tuple(params),
    )[0][0]
    if staged_count >= (occurrence or 1):
        return f"Duplicate reference ({clean_ref})"

    # 2. Check submitted Journal Entries by cheque_no + account + direction + amount
    if tx_type == "Transfer":
        je_count = frappe.db.sql(
            """SELECT COUNT(DISTINCT je.name)
               FROM `tabJournal Entry` je
               INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
               WHERE je.docstatus = 1
                 AND je.cheque_no = %s
                 AND jea.account = %s
                 AND (ABS(jea.debit_in_account_currency - %s) < 0.01 OR ABS(jea.credit_in_account_currency - %s) < 0.01)""",
            (clean_ref, account, amt, amt),
        )[0][0]
    else:
        side_col = "debit_in_account_currency" if tx_type == "Income" else "credit_in_account_currency"
        je_count = frappe.db.sql(
            f"""SELECT COUNT(DISTINCT je.name)
                FROM `tabJournal Entry` je
                INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
                WHERE je.docstatus = 1
                  AND je.cheque_no = %s
                  AND jea.account = %s
                  AND ABS(jea.{side_col} - %s) < 0.01""",
            (clean_ref, account, amt),
        )[0][0]
    if je_count >= (occurrence or 1):
        return f"Already in ledger (Ref: {clean_ref})"
    return ""


def _duplicate_reason(account, item, row_hash, exclude_log=None, occurrence=1):
    staged_dup = _staged_duplicate_reason(row_hash, exclude_log=exclude_log)
    if staged_dup:
        return staged_dup
    tx_dt = item.get("tx_date")
    tx_tp = item.get("tx_type")
    amt = round(flt(item.get("amount") or 0), 2)
    ref_dup = _ref_duplicate_reason(
        account,
        item.get("reference_no"),
        tx_tp,
        amt,
        exclude_log=exclude_log,
        occurrence=occurrence,
    )
    if ref_dup:
        return ref_dup
    if account and tx_dt and amt > 0:
        if tx_tp == "Transfer":
            gl_count = frappe.db.sql(
                """SELECT COUNT(*) FROM `tabGL Entry`
                    WHERE account = %s AND posting_date = %s AND is_cancelled = 0
                      AND (ABS(debit - %s) < 0.01 OR ABS(credit - %s) < 0.01)""",
                (account, tx_dt, amt, amt),
            )[0][0]
        else:
            side_col = "debit" if tx_tp == "Income" else "credit"
            gl_count = frappe.db.sql(
                f"""SELECT COUNT(*) FROM `tabGL Entry`
                    WHERE account = %s AND posting_date = %s AND is_cancelled = 0
                      AND ABS({side_col} - %s) < 0.01""",
                (account, tx_dt, amt),
            )[0][0]
        if gl_count >= (occurrence or 1):
            return "Already in ledger"
    return ""


def _is_duplicate_row(account, item, row_hash):
    return bool(_duplicate_reason(account, item, row_hash))


def _resolve_file_bytes(file_url):
    fdoc = frappe.get_doc("File", {"file_url": file_url})
    content = fdoc.get_content()
    if isinstance(content, str):
        return content.encode("utf-8"), fdoc.file_name or file_url
    return bytes(content), fdoc.file_name or file_url


def _parse_date_val(val, fmt_key="auto"):
    if isinstance(val, (datetime.date, datetime.datetime)):
        return str(val.date() if isinstance(val, datetime.datetime) else val)
    s = str(val or "").strip()
    if not s:
        return None
    if fmt_key in DATE_FORMATS:
        return str(datetime.datetime.strptime(s, DATE_FORMATS[fmt_key]).date())
    for pat in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d-%m-%y", "%d/%m/%y", "%d %b %Y", "%d %b %y", "%d %B %Y", "%m/%d/%Y"):
        try:
            return str(datetime.datetime.strptime(s[:20], pat).date())
        except ValueError:
            continue
    return str(getdate(s))


def _parse_amount_val(val):
    if isinstance(val, (int, float)):
        return flt(val)
    s = str(val or "").strip()
    if not s:
        return 0.0
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1]
    s_low = s.lower()
    if "dr" in s_low and "cr" not in s_low:
        neg = True
    cleaned = re.sub(r"[^0-9.-]", "", s)
    if not cleaned or cleaned in ("-", ".", "-."):
        return 0.0
    num = flt(cleaned)
    return -abs(num) if neg else num


def _normalize_table_rows(matrix, rule):
    date_fmt = getattr(rule, "date_format", "auto") or "auto"
    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"

    header_idx = None
    col_map = {}
    for i, row in enumerate(matrix):
        cells = [str(c or "").strip() for c in row]
        lows = [c.lower() for c in cells]
        has_date = any("date" in c for c in lows)
        has_amt = any(k in c for c in lows for k in ("debit", "credit", "withdrawal", "deposit", "amount", "dr", "cr"))
        if has_date and has_amt:
            header_idx = i
            for idx, h in enumerate(lows):
                if "date" in h and "val" not in h and "date" not in col_map:
                    col_map["date"] = idx
                elif "val" in h and "date" in h and "val_date" not in col_map:
                    col_map["val_date"] = idx
                elif any(k in h for k in ("narr", "particular", "desc", "merchant", "remark", "detail")) and "narration" not in col_map:
                    col_map["narration"] = idx
                elif any(k in h for k in ("ref", "utr", "chq", "cheque", "auth")) and "ref" not in col_map:
                    col_map["ref"] = idx
                elif any(k in h for k in ("debit", "withdrawal", "dr")) and "debit" not in col_map:
                    col_map["debit"] = idx
                elif any(k in h for k in ("credit", "deposit", "cr")) and "credit" not in col_map:
                    col_map["credit"] = idx
                elif "amount" in h and "amt" not in col_map:
                    col_map["amt"] = idx
                elif "bal" in h and "bal" not in col_map:
                    col_map["bal"] = idx
            break

    if header_idx is None:
        return []

    out = []
    for row in matrix[header_idx + 1 :]:
        cells = [str(c or "").strip() if c is not None else "" for c in row]
        if not any(cells):
            continue
        dt_raw = cells[col_map["date"]] if "date" in col_map and col_map["date"] < len(cells) else ""
        if not dt_raw:
            continue
        try:
            tx_dt = _parse_date_val(dt_raw, date_fmt)
        except Exception:
            continue

        tx_type = None
        amt = 0.0
        if "debit" in col_map and col_map["debit"] < len(cells):
            d_val = _parse_amount_val(cells[col_map["debit"]])
            if abs(d_val) > 0:
                tx_type = debit_type
                amt = abs(d_val)
        if tx_type is None and "credit" in col_map and col_map["credit"] < len(cells):
            c_val = _parse_amount_val(cells[col_map["credit"]])
            if abs(c_val) > 0:
                tx_type = credit_type
                amt = abs(c_val)
        if tx_type is None and "amt" in col_map and col_map["amt"] < len(cells):
            raw_a = _parse_amount_val(cells[col_map["amt"]])
            if abs(raw_a) > 0:
                tx_type = credit_type if raw_a > 0 else debit_type
                amt = abs(raw_a)

        if not tx_type or amt <= 0:
            continue

        narr = cells[col_map["narration"]] if "narration" in col_map and col_map["narration"] < len(cells) else ""
        if not narr:
            narr = " ".join(c for c in cells if c)[:140]
        val_dt = None
        if "val_date" in col_map and col_map["val_date"] < len(cells) and cells[col_map["val_date"]]:
            try:
                val_dt = _parse_date_val(cells[col_map["val_date"]], date_fmt)
            except Exception:
                val_dt = None
        ref_no = cells[col_map["ref"]] if "ref" in col_map and col_map["ref"] < len(cells) else ""
        bal_after = _parse_amount_val(cells[col_map["bal"]]) if "bal" in col_map and col_map["bal"] < len(cells) and cells[col_map["bal"]] else None

        out.append({
            "tx_date": tx_dt,
            "value_date": val_dt,
            "tx_type": tx_type,
            "amount": amt,
            "narration": narr,
            "reference_no": ref_no,
            "balance_after": bal_after,
        })
    if _effective_section_filter(rule) == "Interest & Charges Only":
        out = [item for item in out if _is_interest_or_charge_row(item)]
    return out


_INTEREST_CHARGE_KEYWORDS = (
    "interest", "int.", "int ", "debit int", "penal", "penalty",
    "charge", "fee", "gst", "cgst", "sgst", "igst", "cess",
    "processing", "late", "bounce", "cheque return", "insurance",
    "stamp duty", "legal", "valuation", "cersai", "inspection",
)


def _is_home_loan_rule(rule):
    rule_name = (getattr(rule, "rule_name", None) or "").lower()
    target_account = (getattr(rule, "target_account", None) or "").lower()
    combined = f"{rule_name} {target_account}"
    return "home loan" in combined or "loan" in combined


def _effective_section_filter(rule):
    mode = (getattr(rule, "section_filter", None) or "Auto").strip()
    if mode in ("Interest & Charges Only", "All Rows"):
        return mode
    return "Interest & Charges Only" if _is_home_loan_rule(rule) else "All Rows"



def _parse_account_mappings(rule):
    raw = (getattr(rule, "account_mappings", None) or "").strip()
    if not raw:
        return {}
    mappings = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        suffix, rhs = line.split("=", 1)
        suffix = re.sub(r"[^0-9A-Za-z]", "", suffix).upper()
        parts = [p.strip() for p in rhs.split("|")]
        target = parts[0] if len(parts) > 0 else ""
        counter = parts[1] if len(parts) > 1 else ""
        sfilter = parts[2] if len(parts) > 2 else ""
        if suffix and target:
            mappings[suffix] = {
                "target_account": target,
                "default_counter_account": counter,
                "section_filter": sfilter or "Auto",
            }
    return mappings


def _detect_page_account_suffix(page_text, known_suffixes=None):
    if not page_text:
        return None
    upper = page_text.upper()
    search_text = page_text[upper.find("TRANSACTION DETAILS"):] if "TRANSACTION DETAILS" in upper else page_text
    matches = [m.upper() for m in re.findall(r"X{4,}(\d{4,6})", search_text)]
    if known_suffixes:
        for m in matches:
            if m in known_suffixes:
                return m
    return matches[0] if matches else None


class _SectionRuleProxy:
    def __init__(self, base_rule, override):
        self._base = base_rule
        self._override = override or {}

    def __getattr__(self, name):
        if name in self._override and self._override[name]:
            return self._override[name]
        return getattr(self._base, name)


def _is_interest_or_charge_row(item):
    narr = (item.get("narration") or "").lower()
    return any(kw in narr for kw in _INTEREST_CHARGE_KEYWORDS)


def _extract_csv_rows(raw_bytes, rule):
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    return _normalize_table_rows(list(reader), rule)


def _extract_excel_rows(raw_bytes, fname, rule):
    low_fn = (fname or "").lower()
    if low_fn.endswith(".xls"):
        import xlrd
        book = xlrd.open_workbook(file_contents=raw_bytes)
        sheet = book.sheet_by_index(0)
        matrix = [[sheet.cell_value(r, c) for c in range(sheet.ncols)] for r in range(sheet.nrows)]
        return _normalize_table_rows(matrix, rule)
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
    ws = wb.active
    matrix = [list(r) for r in ws.iter_rows(values_only=True)]
    return _normalize_table_rows(matrix, rule)


_HDFC_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{2}/\d{2}/\d{4})\|\s*(?P<time>\d{2}:\d{2})\s+(?P<body>.+?)\s+(?:(?P<sign>[+-])\s*)?C\s*(?P<amt>[0-9,]+(?:\.[0-9]{1,2})?)\s+[a-zA-Z0-9]+$"
)


def _is_hdfc_cc_statement(pages_text, pkey="auto"):
    if (pkey or "").lower() == "hdfc_cc_pdf":
        return True
    joined = "\n".join(pages_text or []).upper()
    if "HDFC BANK CREDIT CARDS" in joined or "CREDIT CARD STATEMENT" in joined:
        return True
    return any(re.search(r"\d{2}/\d{2}/\d{4}\|\s*\d{2}:\d{2}\s+.+?\s+C\s*[0-9,]", t or "") for t in (pages_text or []))


def _clean_hdfc_body(body):
    text = re.sub(r"\s+", " ", (body or "").strip())
    # Strip trailing rewards delta like '+ 50' or '- 5' when present right before amount
    text = re.sub(r"\s+[+-]\s+\d+(?:\.\d+)?\s*$", "", text)
    return text.strip()


def _extract_hdfc_cc_rows(pages_text, rule, mappings, meta=None):
    debit_type = (getattr(rule, "debit_tx_type", None) or "Expense").strip()
    credit_type = (getattr(rule, "credit_tx_type", None) or "Income").strip()
    date_fmt = getattr(rule, "date_format", None) or "auto"
    current_suffix = None
    detected_suffixes = []
    extracted = []

    for page_txt in pages_text or []:
        if not page_txt or not page_txt.strip():
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                current_suffix = detected
        if mappings and current_suffix is None:
            continue

        override = mappings.get(current_suffix) if (mappings and current_suffix) else None
        eff_rule = _SectionRuleProxy(rule, override) if override else rule

        lines = [ln.strip() for ln in page_txt.splitlines() if ln.strip()]
        idx = 0
        while idx < len(lines):
            ln = lines[idx]
            m = _HDFC_TX_LINE_RE.match(ln)
            if m:
                raw_dt = m.group("date")
                try:
                    tx_dt = _parse_date_val(raw_dt, date_fmt)
                except Exception:
                    idx += 1
                    continue
                amt = _parse_amount_val(m.group("amt"))
                if amt is None or amt <= 0:
                    idx += 1
                    continue
                body = _clean_hdfc_body(m.group("body"))
                # Collect trailing continuation fragment if next line is an un-prefixed ref/suffix fragment
                if idx + 1 < len(lines):
                    nxt = lines[idx + 1]
                    if not _HDFC_TX_LINE_RE.match(nxt) and not re.match(r"^[A-Z]{2,}[A-Z0-9\-_/\s]*\(Ref#\s*$", nxt) and not any(h in nxt.upper() for h in ("TRANSACTIONS TOTAL", "REWARDS PROGRAM", "GST SUMMARY", "IMPORTANT INFORMATION", "OFFERS ON YOUR CARD", "PAGE ")):
                        if re.match(r"^[A-Za-z0-9_.-]+\)?$", nxt) or nxt.endswith(")"):
                            body = f"{body} {nxt}".strip()
                            idx += 1
                # If the line immediately above this tx was a wrapped description/ref fragment belonging to the PREVIOUS tx,
                # attach it to extracted[-1] instead of bleeding it into the current tx.
                if extracted and idx > 0:
                    prev = lines[idx - 1]
                    is_prev_fragment = (
                        not _HDFC_TX_LINE_RE.match(prev)
                        and not prev.startswith("Page ")
                        and "CKYC ID" not in prev
                        and not any(h in prev.upper() for h in ("TRANSACTIONS TOTAL", "REWARDS PROGRAM", "GST SUMMARY", "IMPORTANT INFORMATION", "OFFERS ON YOUR CARD", "DATE & TIME", "PAYMENTS/CREDITS"))
                        and not (prev.isupper() and len(prev.split()) <= 5 and "(REF#" not in prev.upper())
                    )
                    if is_prev_fragment:
                        clean_prev = re.sub(r"\s+[+-]\s+\d+(?:\.\d+)?\s*$", "", prev).strip()
                        if clean_prev and clean_prev not in extracted[-1]["narration"]:
                            extracted[-1]["narration"] = f"{extracted[-1]['narration']} {clean_prev}"[:240]
                            ref_p = re.search(r"\(Ref#\s*([^)]+)\)", extracted[-1]["narration"], flags=re.IGNORECASE)
                            if ref_p:
                                extracted[-1]["reference_no"] = ref_p.group(1).strip()

                upper_body = body.upper()
                has_plus_prefix = bool(re.match(r"^[+-]\s+", body)) or bool(re.search(r"\s+\+\s+[0-9,]", body))
                is_credit = (
                    m.group("sign") == "+"
                    or has_plus_prefix
                    or "BPPY PYMT" in upper_body
                    or "CREDIT CARD PAYMENT" in upper_body
                    or upper_body.startswith("REV ")
                    or upper_body.startswith("REF ")
                )
                tx_type = credit_type if is_credit else debit_type
                ref_m = re.search(r"\(Ref#\s*([^)]+)\)", body, flags=re.IGNORECASE)
                ref_no = ref_m.group(1).strip() if ref_m else ""
                item = {
                    "tx_date": tx_dt,
                    "value_date": tx_dt,
                    "tx_type": tx_type,
                    "amount": amt,
                    "narration": body[:240],
                    "reference_no": ref_no,
                    "balance_after": None,
                }
                if override:
                    item["target_account"] = override["target_account"]
                    if override.get("default_counter_account"):
                        item["suggested_account"] = override["default_counter_account"]
                extracted.append(item)
            idx += 1

    if _effective_section_filter(rule) == "Interest & Charges Only":
        extracted = [item for item in extracted if _is_interest_or_charge_row(item)]
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


_SBI_CC_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{2}\s+[A-Za-z]{3}\s+\d{2})\s+(?P<body>.+?)\s+(?P<amt>[0-9,]+\.\d{2})\s+(?P<dc>[CD])(?:\s+.*)?$"
)


def _is_sbi_cc_statement(pages_text, pkey="auto"):
    if pkey == "sbi_cc":
        return True
    if pkey != "auto":
        return False
    joined = "\n".join((pages_text or [])[:2]).upper()
    return "SBI CARD" in joined and (
        "GSTIN OF SBI CARD" in joined
        or "CREDIT CARD NUMBER" in joined
        or "CARD CASHBACK SUMMARY" in joined
    )


def _extract_sbi_cc_rows(pages_text, rule, mappings, meta=None):
    from datetime import datetime

    date_fmt = getattr(rule, "date_format", "auto") or "auto"
    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    extracted = []
    detected_suffixes = []
    current_suffix = None

    for page_txt in (pages_text or []):
        if not page_txt or not page_txt.strip():
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                current_suffix = detected
        override = mappings.get(current_suffix) if (mappings and current_suffix) else None

        for raw_ln in page_txt.splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            m = _SBI_CC_TX_LINE_RE.match(ln)
            if not m:
                continue
            raw_dt = m.group("date").strip()
            try:
                tx_dt = _parse_date_val(raw_dt, date_fmt)
            except Exception:
                try:
                    tx_dt = datetime.strptime(raw_dt, "%d %b %y").date().isoformat()
                except Exception:
                    continue
            amt = _parse_amount_val(m.group("amt"))
            if amt is None or amt <= 0:
                continue
            body = re.sub(r"\s+", " ", m.group("body")).strip()
            is_credit = m.group("dc").upper() == "C"
            tx_type = credit_type if is_credit else debit_type
            ref_m = re.search(r"\b([0-9A-Z]{16,})\b", body)
            ref_no = ref_m.group(1) if ref_m else ""
            item = {
                "tx_date": tx_dt,
                "value_date": tx_dt,
                "tx_type": tx_type,
                "amount": amt,
                "narration": body[:240],
                "reference_no": ref_no,
                "balance_after": None,
            }
            if override:
                item["target_account"] = override["target_account"]
                if override.get("default_counter_account"):
                    item["suggested_account"] = override["default_counter_account"]
            extracted.append(item)

    if _effective_section_filter(rule) == "Interest & Charges Only":
        extracted = [item for item in extracted if _is_interest_or_charge_row(item)]
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


_AU_CC_DAY_AMT_RE = re.compile(
    r"^(?P<day>\d{2})\s+(?P<sign>[+-])?(?:₹|Rs\.?|INR)?\s*(?P<amt>[0-9,]+\.\d{2})$"
)
_AU_CC_MON_YR_DC_RE = re.compile(
    r"^(?P<mon>[A-Za-z]{3})\s+(?P<yr>\d{2})\s+(?P<dc>Dr|Cr)(?:\s+.*)?$",
    flags=re.IGNORECASE,
)


def _is_au_cc_statement(pages_text, pkey="auto"):
    if pkey == "au_cc":
        return True
    if pkey != "auto":
        return False
    joined = "\n".join((pages_text or [])[:2]).upper()
    return "YOUR TRANSACTIONS" in joined and (
        "AU0101" in joined
        or "AUBL0CCARDS" in joined
        or "AU CREDIT CARD" in joined
        or "LIT CREDIT CARD" in joined
        or "AU SMALL FINANCE" in joined
    )


def _extract_au_cc_rows(pages_text, rule, mappings, meta=None):
    from datetime import datetime

    date_fmt = getattr(rule, "date_format", "auto") or "auto"
    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    extracted = []
    detected_suffixes = []
    current_suffix = None

    for page_txt in (pages_text or []):
        if not page_txt or "Your Transactions" not in page_txt:
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                current_suffix = detected
        override = mappings.get(current_suffix) if (mappings and current_suffix) else None

        tx_section = page_txt[page_txt.find("Your Transactions") + len("Your Transactions") :]
        lines = [ln.strip() for ln in tx_section.splitlines() if ln.strip()]
        idx = 0
        while idx + 2 < len(lines):
            ln = lines[idx]
            low = ln.lower()
            if low.startswith("subscribe for amazing") or low.startswith("reward points") or re.match(r"^page\s+\d+\s+of\s+\d+", low):
                break
            m_amt = _AU_CC_DAY_AMT_RE.match(lines[idx + 1])
            m_dc = _AU_CC_MON_YR_DC_RE.match(lines[idx + 2])
            if m_amt and m_dc:
                raw_dt = f"{m_amt.group('day')} {m_dc.group('mon')} {m_dc.group('yr')}"
                try:
                    tx_dt = _parse_date_val(raw_dt, date_fmt)
                except Exception:
                    try:
                        tx_dt = datetime.strptime(raw_dt, "%d %b %y").date().isoformat()
                    except Exception:
                        idx += 3
                        continue
                amt = _parse_amount_val(m_amt.group("amt"))
                if amt is not None and amt > 0:
                    is_credit = m_dc.group("dc").lower() == "cr" or m_amt.group("sign") == "+"
                    tx_type = credit_type if is_credit else debit_type
                    narration = re.sub(r"\s+", " ", ln).strip()
                    item = {
                        "tx_date": tx_dt,
                        "value_date": tx_dt,
                        "tx_type": tx_type,
                        "amount": amt,
                        "narration": narration[:240],
                        "reference_no": "",
                        "balance_after": None,
                    }
                    if override:
                        item["target_account"] = override["target_account"]
                        if override.get("default_counter_account"):
                            item["suggested_account"] = override["default_counter_account"]
                    extracted.append(item)
                idx += 3
                continue
            idx += 1

    if _effective_section_filter(rule) == "Interest & Charges Only":
        extracted = [item for item in extracted if _is_interest_or_charge_row(item)]
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


_KOTAK_CC_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{2}-[A-Za-z]{3}-\d{4})\s+(?P<body>.+?)\s+(?P<amt>[0-9,]+\.\d{2})(?:\s+(?P<cr>Cr))?$",
    flags=re.IGNORECASE,
)


def _is_kotak_cc_statement(pages_text, pkey="auto"):
    if pkey == "kotak_cc":
        return True
    if pkey != "auto":
        return False
    joined = "\n".join((pages_text or [])[:2]).upper()
    return (
        "KOTAK" in joined
        or "27AAACK4409J3ZI" in joined
    ) and (
        "TRANSACTIONS DETAILS" in joined
        or "MONTHLY STATEMENT FOR YOUR" in joined
        or "CREDIT CARD" in joined
    )


def _extract_kotak_cc_rows(pages_text, rule, mappings, meta=None):
    from datetime import datetime

    date_fmt = getattr(rule, "date_format", "auto") or "auto"
    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    extracted = []
    detected_suffixes = []
    current_suffix = None

    for page_txt in (pages_text or []):
        if not page_txt or not page_txt.strip():
            continue
        if page_txt.lstrip().upper().startswith("MOST IMPORTANT TERMS"):
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                current_suffix = detected
        override = mappings.get(current_suffix) if (mappings and current_suffix) else None

        in_credits_section = False
        for raw_ln in page_txt.splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            up = ln.upper()
            if up.startswith("PAYMENTS AND OTHER CREDITS"):
                in_credits_section = True
                continue
            if up.startswith("PURCHASES MADE IN THIS CYCLE") or up.startswith("OTHER FEES"):
                in_credits_section = False
                continue
            if up.startswith("NEED QUICK ACCESS?") or up.startswith("MOST IMPORTANT TERMS"):
                break
            m = _KOTAK_CC_TX_LINE_RE.match(ln)
            if not m:
                continue
            raw_dt = m.group("date").strip()
            try:
                tx_dt = _parse_date_val(raw_dt, date_fmt)
            except Exception:
                try:
                    tx_dt = datetime.strptime(raw_dt, "%d-%b-%Y").date().isoformat()
                except Exception:
                    continue
            amt = _parse_amount_val(m.group("amt"))
            if amt is None or amt <= 0:
                continue
            body = re.sub(r"\s+", " ", m.group("body")).strip()
            is_credit = bool(m.group("cr")) or in_credits_section
            tx_type = credit_type if is_credit else debit_type
            ref_m = re.search(r"\b([0-9A-Z]{16,})\b", body)
            ref_no = ref_m.group(1) if ref_m else ""
            item = {
                "tx_date": tx_dt,
                "value_date": tx_dt,
                "tx_type": tx_type,
                "amount": amt,
                "narration": body[:240],
                "reference_no": ref_no,
                "balance_after": None,
            }
            if override:
                item["target_account"] = override["target_account"]
                if override.get("default_counter_account"):
                    item["suggested_account"] = override["default_counter_account"]
            extracted.append(item)

    if _effective_section_filter(rule) == "Interest & Charges Only":
        extracted = [item for item in extracted if _is_interest_or_charge_row(item)]
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


_HDFC_BANK_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{2}/\d{2}/\d{4})\s+(?P<body>.+?)\s+(?P<wd>[\d,]+\.\d{2})\s+(?P<dep>[\d,]+\.\d{2})\s+(?P<bal>[\d,]+\.\d{2})$"
)


def _is_hdfc_bank_statement(pages_text, pkey="auto"):
    if pkey == "hdfc_bank":
        return True
    if pkey != "auto":
        return False
    joined = "\n".join((pages_text or [])[:2]).upper()
    return (
        ("HDFC" in joined or "SAVINGS ACCOUNT DETAILS" in joined)
        and "TXN DATE" in joined
        and "WITHDRAWALS" in joined
        and "DEPOSITS" in joined
        and "CLOSING BALANCE" in joined
    )


def _extract_hdfc_bank_rows(pages_text, rule, mappings, meta=None):
    date_fmt = getattr(rule, "date_format", "auto") or "auto"
    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    extracted = []
    detected_suffixes = []
    current_suffix = None

    def _flush(item):
        if not item:
            return
        body = re.sub(r"\s+", " ", item["narration"]).strip()
        if not item["reference_no"]:
            ref_m = re.search(r"\bRef\s+([0-9A-Za-z-]+)\b", body, re.IGNORECASE)
            if ref_m:
                item["reference_no"] = ref_m.group(1)
        if not item["value_date"]:
            vdt_m = re.search(r"\bValue\s+Dt\s+(\d{2}/\d{2}/\d{4})\b", body, re.IGNORECASE)
            if vdt_m:
                try:
                    item["value_date"] = _parse_date_val(vdt_m.group(1), "DD/MM/YYYY")
                except Exception:
                    pass
        if not item["value_date"]:
            item["value_date"] = item["tx_date"]
        item["narration"] = body[:240]
        extracted.append(item)

    for page_txt in (pages_text or []):
        if not page_txt or not page_txt.strip():
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                current_suffix = detected
        override = mappings.get(current_suffix) if (mappings and current_suffix) else None

        in_table = False
        current_item = None
        for raw_ln in page_txt.splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            up = ln.upper()
            if up.startswith("TXN DATE") and "WITHDRAWALS" in up and "CLOSING BALANCE" in up:
                in_table = True
                continue
            if not in_table:
                continue
            if up.startswith("SUMMARY") or up.startswith("*** END OF STATEMENT"):
                _flush(current_item)
                current_item = None
                in_table = False
                break

            m = _HDFC_BANK_TX_LINE_RE.match(ln)
            if m:
                _flush(current_item)
                current_item = None
                raw_dt = m.group("date").strip()
                try:
                    tx_dt = _parse_date_val(raw_dt, "DD/MM/YYYY" if date_fmt == "auto" else date_fmt)
                except Exception:
                    continue
                wd = _parse_amount_val(m.group("wd")) or 0.0
                dep = _parse_amount_val(m.group("dep")) or 0.0
                bal = _parse_amount_val(m.group("bal"))
                if wd <= 0 and dep <= 0:
                    continue
                is_credit = dep > 0
                current_item = {
                    "tx_date": tx_dt,
                    "value_date": None,
                    "tx_type": credit_type if is_credit else debit_type,
                    "amount": dep if is_credit else wd,
                    "narration": m.group("body").strip(),
                    "reference_no": "",
                    "balance_after": bal,
                }
                if override:
                    current_item["target_account"] = override["target_account"]
                    if override.get("default_counter_account"):
                        current_item["suggested_account"] = override["default_counter_account"]
            elif current_item is not None:
                current_item["narration"] += " " + ln

        _flush(current_item)

    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


_CANARA_BANK_TX_LINE_RE = re.compile(
    r"^(?P<date>\d{2}-[A-Za-z]{3}-\d{4})\s+(?:(?P<body>.*?)\s+)?(?P<amt>[\d,]+\.\d{2})\s+(?P<bal>[\d,]+\.\d{2})$"
)


def _is_canara_bank_statement(pages_text, pkey="auto"):
    if pkey == "canara_bank":
        return True
    if pkey != "auto":
        return False
    joined = "\n".join((pages_text or [])[:2]).upper()
    return (
        ("CANARA" in joined or "E-PASS SHEET" in joined)
        and "OPENING BALANCE" in joined
    )


def _extract_canara_bank_rows(pages_text, rule, mappings, meta=None):
    from datetime import datetime

    debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
    credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
    extracted = []
    detected_suffixes = []
    current_suffix = None
    prev_bal = None
    in_table = False
    pending_narr = []

    for page_txt in (pages_text or []):
        if not page_txt or not page_txt.strip():
            continue
        detected = _detect_page_account_suffix(page_txt, mappings.keys() if mappings else None)
        if detected:
            if detected not in detected_suffixes:
                detected_suffixes.append(detected)
            if mappings:
                current_suffix = detected
        override = mappings.get(current_suffix) if (mappings and current_suffix) else None

        current_item = None
        for raw_ln in page_txt.splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            up = ln.upper()
            if up.startswith("OPENING BALANCE "):
                m_ob = re.search(r"([\d,]+\.\d{2})", ln)
                if m_ob and prev_bal is None:
                    prev_bal = _parse_amount_val(m_ob.group(1))
                in_table = True
                continue
            if not in_table:
                continue
            if up.startswith("OPENING BALANCE:") or up.startswith("CLOSING BALANCE:") or "END OF STATEMENT" in up:
                if current_item:
                    current_item["narration"] = re.sub(r"\s+", " ", current_item["narration"]).strip()[:240]
                    extracted.append(current_item)
                    current_item = None
                break

            m = _CANARA_BANK_TX_LINE_RE.match(ln)
            if m:
                if current_item:
                    current_item["narration"] = re.sub(r"\s+", " ", current_item["narration"]).strip()[:240]
                    extracted.append(current_item)
                    current_item = None
                raw_dt = m.group("date").strip()
                try:
                    tx_dt = datetime.strptime(raw_dt, "%d-%b-%Y").date().isoformat()
                except Exception:
                    pending_narr = []
                    continue
                amt = _parse_amount_val(m.group("amt")) or 0.0
                bal = _parse_amount_val(m.group("bal"))
                if amt <= 0:
                    pending_narr = []
                    continue
                is_credit = (bal >= prev_bal) if (prev_bal is not None and bal is not None) else True
                if bal is not None:
                    prev_bal = bal
                narr_parts = pending_narr + ([m.group("body").strip()] if m.group("body") else [])
                pending_narr = []
                current_item = {
                    "tx_date": tx_dt,
                    "value_date": tx_dt,
                    "tx_type": credit_type if is_credit else debit_type,
                    "amount": amt,
                    "narration": " ".join(narr_parts),
                    "reference_no": "",
                    "balance_after": bal,
                }
                if override:
                    current_item["target_account"] = override["target_account"]
                    if override.get("default_counter_account"):
                        current_item["suggested_account"] = override["default_counter_account"]
            else:
                if current_item is not None:
                    current_item["narration"] += " " + ln
                else:
                    pending_narr.append(ln)

        if current_item:
            current_item["narration"] = re.sub(r"\s+", " ", current_item["narration"]).strip()[:240]
            extracted.append(current_item)

    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


def _extract_pdf_rows(raw_bytes, rule, meta=None):
    import pdfplumber
    from pypdf import PdfReader

    pwd = None
    if hasattr(rule, "get_password"):
        try:
            pwd = rule.get_password("pdf_password")
        except frappe.ValidationError:
            pwd = None
    elif isinstance(rule, dict):
        pwd = rule.get("pdf_password")
    pdf_stream = io.BytesIO(raw_bytes)
    reader = PdfReader(pdf_stream)
    if reader.is_encrypted:
        if not pwd:
            raise ValueError("PDF is password protected; set the PDF Password on the rule.")
        if not reader.decrypt(pwd):
            raise ValueError("Incorrect PDF password.")
        writer = io.BytesIO()
        from pypdf import PdfWriter
        pw = PdfWriter()
        for page in reader.pages:
            pw.add_page(page)
        pw.write(writer)
        pdf_stream = io.BytesIO(writer.getvalue())
    pdf_stream.seek(0)

    mappings = _parse_account_mappings(rule)
    pkey = (getattr(rule, "parser_key", "auto") or "auto").lower()
    current_suffix = None
    detected_suffixes = []
    extracted = []
    with pdfplumber.open(pdf_stream) as pdf:
        pages_text = [page.extract_text() or "" for page in pdf.pages]
        if _is_sbi_cc_statement(pages_text, pkey=pkey):
            return _extract_sbi_cc_rows(pages_text, rule, mappings, meta=meta)
        if _is_au_cc_statement(pages_text, pkey=pkey):
            return _extract_au_cc_rows(pages_text, rule, mappings, meta=meta)
        if _is_kotak_cc_statement(pages_text, pkey=pkey):
            return _extract_kotak_cc_rows(pages_text, rule, mappings, meta=meta)
        if _is_hdfc_cc_statement(pages_text, pkey=pkey):
            return _extract_hdfc_cc_rows(pages_text, rule, mappings, meta=meta)
        if _is_hdfc_bank_statement(pages_text, pkey=pkey):
            return _extract_hdfc_bank_rows(pages_text, rule, mappings, meta=meta)
        if _is_canara_bank_statement(pages_text, pkey=pkey):
            return _extract_canara_bank_rows(pages_text, rule, mappings, meta=meta)
        for page, txt in zip(pdf.pages, pages_text):
            if "TRANSACTION DETAILS" in txt.upper():
                detected = _detect_page_account_suffix(txt, mappings.keys() if mappings else None)
                if detected:
                    if detected not in detected_suffixes:
                        detected_suffixes.append(detected)
                    if mappings:
                        current_suffix = detected
            if mappings and current_suffix is None:
                continue

            override = mappings.get(current_suffix) if (mappings and current_suffix) else None
            eff_rule = _SectionRuleProxy(rule, override) if override else rule

            page_rows = []
            tables = page.extract_tables() or []
            for tbl in tables:
                page_rows.extend(_normalize_table_rows(tbl, eff_rule))
            if not page_rows and not extracted:
                if txt.strip():
                    lines = [line.split("  ") for line in txt.splitlines() if line.strip()]
                    page_rows.extend(_normalize_table_rows(lines, eff_rule))
                else:
                    try:
                        import pytesseract
                        img = page.to_image(resolution=200).original
                        ocr_txt = pytesseract.image_to_string(img) or ""
                        lines = [line.split("  ") for line in ocr_txt.splitlines() if line.strip()]
                        page_rows.extend(_normalize_table_rows(lines, eff_rule))
                    except Exception:
                        pass

            if override:
                for r in page_rows:
                    r["target_account"] = override["target_account"]
                    if override.get("default_counter_account") and not r.get("suggested_account"):
                        r["suggested_account"] = override["default_counter_account"]
            extracted.extend(page_rows)
    if isinstance(meta, dict):
        meta["detected_suffixes"] = detected_suffixes
    return extracted


def _extract_rows_from_file(file_url, rule, meta=None):
    raw_bytes, fname = _resolve_file_bytes(file_url)
    pkey = (getattr(rule, "parser_key", "auto") or "auto").lower()
    low_fn = (fname or "").lower()
    if pkey == "csv_generic" or (pkey == "auto" and low_fn.endswith(".csv")):
        return _extract_csv_rows(raw_bytes, rule)
    if pkey == "excel_generic" or (pkey == "auto" and (low_fn.endswith(".xlsx") or low_fn.endswith(".xls"))):
        return _extract_excel_rows(raw_bytes, fname, rule)
    return _extract_pdf_rows(raw_bytes, rule, meta=meta)


def _resolve_family_mapping_for_account(company, account):
    if not company or not account:
        return None
    try:
        settings = frappe.get_single("Family Accounting Settings")
    except Exception:
        return None
    if company != settings.primary_company:
        return None
    for m in (settings.company_mappings or []):
        if m.family_company and m.primary_clearing_account == account:
            return m
    return None


def _set_je_reference(je_name, ref_no, post_date):
    clean_ref = (ref_no or "").strip()[:140]
    if not je_name or not clean_ref:
        return
    frappe.db.set_value(
        "Journal Entry",
        je_name,
        {"cheque_no": clean_ref, "cheque_date": post_date},
        update_modified=False,
    )


def _create_ledger_entry_for_row(log_doc, row):
    company = log_doc.company
    target_account = getattr(row, "target_account", None) or log_doc.target_account
    if not company or not target_account:
        frappe.throw("Email Statement Log requires company and target_account before importing.")

    amt = flt(row.amount)
    if amt <= 0:
        frappe.throw("Staged row amount must be positive.")

    tx_type = row.tx_type or "Expense"
    orig_tx_type = getattr(row, "orig_tx_type", None) or ""
    is_inflow_transfer = (tx_type == "Transfer" and orig_tx_type == "Income")
    ref_no = (row.reference_no or "").strip()
    desc = (row.narration or "").strip()
    if ref_no:
        desc = f"{desc} [Ref: {ref_no}]" if desc else f"Ref: {ref_no}"

    counter_acc = row.suggested_account
    tags = []
    payload = {
        "transaction_type": tx_type,
        "description": desc,
        "amount": amt,
        "source_account": (counter_acc or "") if (tx_type == "Income" or is_inflow_transfer) else target_account,
        "destination_account": target_account if (tx_type == "Income" or is_inflow_transfer) else (counter_acc or ""),
        "notes": desc,
        "tags": tags,
    }
    rule_res = evaluate_rules(payload, company=company)
    if rule_res.get("skipped"):
        matched_titles = ", ".join(r.get("title") or r.get("rule_name") or "" for r in (rule_res.get("matched_rules") or []))
        return "Skipped", f"Skipped by rule: {matched_titles}" if matched_titles else "Skipped by rule"
    mut = rule_res.get("payload") or payload
    tx_type = mut.get("transaction_type") or tx_type
    amt = flt(mut.get("amount") or amt)
    desc = (mut.get("description") or desc).strip()
    tags = mut.get("tags") or []
    if tx_type == "Income":
        if mut.get("source_account"):
            counter_acc = mut["source_account"]
    elif tx_type == "Transfer":
        src = mut.get("source_account") or ""
        dst = mut.get("destination_account") or ""
        counter_acc = (src if dst == target_account else dst) or counter_acc
    else:
        if mut.get("destination_account"):
            counter_acc = mut["destination_account"]

    fam_map = _resolve_family_mapping_for_account(company, counter_acc)
    fam_company = (getattr(row, "family_company", None) or "").strip()
    fam_tx_type = (getattr(row, "family_tx_type", None) or "").strip()
    if fam_map:
        if not fam_company:
            fam_company = fam_map.family_company
        if not fam_tx_type:
            fam_tx_type = "Settlement Received" if tx_type == "Income" else ("Refund on Behalf" if float(getattr(row, "amount", 0) or 0) < 0 else "Expense Paid on Behalf")
        tx_type = "Family"

    if tx_type == "Family" and fam_company:
        post_date = str(getdate(row.tx_date))
        ft = frappe.new_doc("Family Transaction")
        ft.posting_date = post_date
        ft.transaction_type = fam_tx_type or "Expense Paid on Behalf"
        ft.primary_company = company
        ft.funding_account = target_account
        ft.family_company = fam_company
        ft.amount = amt
        ft.description = desc or f"Family: {fam_company}"
        ft.flags.ignore_permissions = True
        ft.insert()
        ft.submit()
        if getattr(ft, "primary_journal_entry", None):
            if ref_no:
                _set_je_reference(ft.primary_journal_entry, ref_no, post_date)
            if tags:
                DocTags("Journal Entry").add(ft.primary_journal_entry, *tags)
        return "Family Transaction", ft.name

    if not counter_acc:
        return "Unmatched", f"No counter account resolved for row {row.line_no}"

    post_date = str(getdate(row.tx_date))

    raw_splits = getattr(row, "splits_json", None)
    if raw_splits:
        import json
        split_rows = json.loads(raw_splits) if isinstance(raw_splits, str) else raw_splits
        if isinstance(split_rows, list) and len(split_rows) > 0:
            clean_splits = []
            for s in split_rows:
                s_acc = (s.get("account") or "").strip()
                s_amt = flt(s.get("amount"))
                if not s_acc or s_amt <= 0:
                    frappe.throw("Each split row requires an account and amount > 0.")
                clean_splits.append({"account": s_acc, "amount": s_amt})
            if abs(sum(s["amount"] for s in clean_splits) - amt) > 0.01:
                frappe.throw(f"Split amounts must equal row amount ({amt}).")
            je = frappe.new_doc("Journal Entry")
            je.voucher_type = "Journal Entry"
            je.company = company
            je.posting_date = post_date
            je.user_remark = desc
            if ref_no:
                je.cheque_no = ref_no[:140]
                je.cheque_date = post_date
            if tx_type == "Income" or is_inflow_transfer:
                je.append("accounts", {"account": target_account, "debit_in_account_currency": amt})
                for s in clean_splits:
                    je.append("accounts", {"account": s["account"], "credit_in_account_currency": s["amount"]})
            else:
                je.append("accounts", {"account": target_account, "credit_in_account_currency": amt})
                for s in clean_splits:
                    je.append("accounts", {"account": s["account"], "debit_in_account_currency": s["amount"]})
            je.flags.ignore_permissions = True
            je.insert()
            je.submit()
            if tags:
                DocTags("Journal Entry").add(je.name, *tags)
            return "Journal Entry", je.name

    to_root_type = frappe.db.get_value("Account", counter_acc, "root_type")

    if tx_type == "Expense" and to_root_type == "Expense" and frappe.db.exists("DocType", "Quick Expense"):
        qe = frappe.new_doc("Quick Expense")
        qe.posting_date = post_date
        qe.company = company
        qe.paid_from = target_account
        qe.expense_account = counter_acc
        qe.amount = amt
        qe_desc = desc or counter_acc
        if ref_no:
            ref_suffix = f" [Ref: {ref_no}]"
            if ref_suffix not in qe_desc:
                qe_desc = f"{qe_desc}{ref_suffix}"
            if len(qe_desc) > 140:
                base_max = max(0, 140 - len(ref_suffix))
                base_text = qe_desc.replace(ref_suffix, "").rstrip()[:base_max]
                qe_desc = f"{base_text}{ref_suffix}"[:140]
        else:
            qe_desc = qe_desc[:140]
        qe.description = qe_desc
        qe.flags.ignore_permissions = True
        qe.insert()
        qe.submit()
        if getattr(qe, "journal_entry", None):
            if ref_no:
                _set_je_reference(qe.journal_entry, ref_no, post_date)
            if tags:
                DocTags("Journal Entry").add(qe.journal_entry, *tags)
        return "Quick Expense", qe.name

    je = frappe.new_doc("Journal Entry")
    je.voucher_type = "Journal Entry"
    je.company = company
    je.posting_date = post_date
    je.user_remark = desc or f"{tx_type}: {target_account} -> {counter_acc}"
    if ref_no:
        je.cheque_no = ref_no[:140]
        je.cheque_date = post_date

    if tx_type == "Expense":
        dr_acc, cr_acc = counter_acc, target_account
    elif tx_type == "Income":
        dr_acc, cr_acc = target_account, counter_acc
    elif is_inflow_transfer:
        dr_acc = mut.get("destination_account") or target_account
        cr_acc = mut.get("source_account") or counter_acc
    else:
        dr_acc = mut.get("destination_account") or counter_acc
        cr_acc = mut.get("source_account") or target_account

    je.append("accounts", {"account": dr_acc, "debit_in_account_currency": amt, "credit_in_account_currency": 0})
    je.append("accounts", {"account": cr_acc, "debit_in_account_currency": 0, "credit_in_account_currency": amt})
    je.flags.ignore_permissions = True
    je.insert()
    je.submit()
    if tags:
        DocTags("Journal Entry").add(je.name, *tags)
    return "Journal Entry", je.name


def _fetch_unread_statement_messages(email_account=None):
    email_account = email_account or frappe.db.get_single_value("Family Accounting Settings", "statement_email_account")
    if not email_account:
        return []

    comms = []
    page_size = 100
    max_fetch = 500
    for start in range(0, max_fetch, page_size):
        batch = frappe.get_all(
            "Communication",
            filters={
                "communication_type": "Communication",
                "sent_or_received": "Received",
                "email_account": email_account,
            },
            fields=["name", "message_id", "sender", "subject", "content", "text_content", "communication_date", "creation"],
            order_by="creation desc",
            start=start,
            page_length=page_size,
        )
        if not batch:
            break
        comms.extend(batch)
        if len(batch) < page_size:
            break
    messages = []
    for c in comms:
        mid = (c.get("message_id") or c.get("name") or "").strip()
        if not mid or frappe.db.exists("Email Statement Log", {"message_id": mid}):
            continue

        files = frappe.get_all(
            "File",
            filters={"attached_to_doctype": "Communication", "attached_to_name": c["name"]},
            fields=["name", "file_name"],
        )
        attachments = []
        for f in files:
            try:
                fdoc = frappe.get_doc("File", f["name"])
                content = fdoc.get_content()
                if isinstance(content, str):
                    content = content.encode("utf-8")
                attachments.append({"filename": f["file_name"], "content": content})
            except Exception:
                frappe.log_error(frappe.get_traceback(), f"Failed reading attachment {f['name']}")

        body = c.get("text_content") or c.get("content") or ""
        messages.append({
            "message_id": mid,
            "received_on": _extract_forwarded_date(body) or c.get("communication_date") or c.get("creation"),
            "from_address": (c.get("sender") or "").strip(),
            "subject": (c.get("subject") or "").strip(),
            "body": body,
            "attachments": attachments,
        })
    return messages
