import csv
import datetime
import fnmatch
import hashlib
import io
import os
import re
import frappe
from frappe.desk.doctype.tag.tag import DocTags
from frappe.utils import flt, getdate
from family_erp.api.portal_common import escape_like, locked_update_default_json
from family_erp.utils.family_group import (
    get_all_active_family_groups,
    get_company_mapping,
    get_group_settings_for_company,
)
from family_erp.utils.rules_engine import evaluate_rules

MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 100
ALLOWED_STATEMENT_EXTS = (".pdf", ".csv", ".xlsx", ".xls")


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


def _resolve_inbound_group_for_message(msg):
    """Resolve target Family Group from catch-all recipient alias (`<slug>@in.domain`)."""
    from family_erp.api.groups import resolve_group_by_inbound_alias

    if not isinstance(msg, dict):
        return None
    for key in ("recipients", "recipient", "to", "cc"):
        raw = msg.get(key) or ""
        for part in re.split(r"[,;]+", str(raw)):
            fg = resolve_group_by_inbound_alias(part)
            if fg:
                return fg
    return None


def _get_company_forwarders(company):
    if not company:
        return []
    settings = get_group_settings_for_company(company)
    out = []
    for r in (getattr(settings, "statement_forwarders", None) or []):
        if (r.company or "") != company:
            continue
        clean = (r.email or "").strip().lower()
        if clean and clean not in out:
            out.append(clean)
    return out


def _build_forwarder_company_map():
    """Return a 1:1 `{email_lower: company}` map across all active Family Groups and legacy settings.

    If the same email is mapped to multiple distinct companies (dirty data), its entry is
    set to `None` (ambiguous -> fail closed) and an error is logged.
    """
    fwd_map = {}
    conflicts = set()

    def _register(email_val, comp_val):
        clean_email = (email_val or "").strip().lower()
        clean_comp = (comp_val or "").strip()
        if not clean_email or not clean_comp:
            return
        if clean_email in conflicts:
            return
        existing = fwd_map.get(clean_email)
        if existing and existing != clean_comp:
            conflicts.add(clean_email)
            fwd_map[clean_email] = None
            frappe.log_error(
                title=f"Forwarder email conflict: {clean_email}",
                message=(
                    f"Authorised forwarder email '{clean_email}' is mapped to multiple companies "
                    f"('{existing}' and '{clean_comp}'). Failing closed until resolved to 1:1."
                ),
            )
            return
        fwd_map[clean_email] = clean_comp

    try:
        if frappe.db.table_exists("Family Group"):
            rows = frappe.db.sql(
                """SELECT sf.email, sf.company
                   FROM `tabStatement Forwarder` sf
                   INNER JOIN `tabFamily Group` fg
                     ON sf.parent = fg.name AND sf.parenttype = 'Family Group'
                   WHERE fg.is_active = 1""",
                as_dict=True,
            )
            for r in rows or []:
                _register(r.get("email"), r.get("company"))
    except Exception:
        pass

    try:
        settings = frappe.get_single("Family Accounting Settings")
        for r in (getattr(settings, "statement_forwarders", None) or []):
            _register(getattr(r, "email", None), getattr(r, "company", None))
    except Exception:
        pass

    return fwd_map


def _is_shared_email_account(email_account):
    """Return True if `email_account` is shared across multiple companies/groups."""
    ea = (email_account or "").strip()
    if not ea or ea.startswith(INBOX_PREFIX):
        return False
    try:
        if not frappe.db.table_exists("Family Group"):
            return False
        owners = frappe.db.sql(
            """SELECT DISTINCT primary_company
               FROM `tabFamily Group`
               WHERE is_active = 1 AND statement_email_account = %s""",
            (ea,),
            pluck=True,
        ) or []
        if len(owners) > 1:
            return True
        if len(owners) == 1:
            fwd_companies = frappe.db.sql(
                """SELECT DISTINCT sf.company
                   FROM `tabStatement Forwarder` sf
                   INNER JOIN `tabFamily Group` fg
                     ON sf.parent = fg.name AND sf.parenttype = 'Family Group'
                   WHERE fg.is_active = 1
                     AND fg.statement_email_account = %s
                     AND COALESCE(TRIM(sf.company), '') != ''""",
                (ea,),
                pluck=True,
            ) or []
            if len(fwd_companies) > 1:
                return True
    except Exception:
        return False
    return False


def _extract_recipient_emails(msg):
    """Extract deduplicated lowercase bare email addresses from recipient headers."""
    out = []
    if not isinstance(msg, dict):
        return out
    for key in ("recipients", "recipient", "to", "cc"):
        raw = msg.get(key) or ""
        for addr in re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", str(raw)):
            clean = addr.strip().lower()
            if clean and clean not in out:
                out.append(clean)
    return out


def _verify_autoforward_header_via_imap(email_account, message_id, candidate_emails):
    """Verify via IMAP header peek that Gmail/provider auto-forwarded `message_id` from a candidate email.

    Checks `X-Forwarded-For` (source address) and `Resent-From` headers using `BODY.PEEK[HEADER.FIELDS ...]`.
    Returns the verified lowercase email address, or `None` if not verified or on any error (fail closed).
    """
    import email as email_mod
    import imaplib

    candidates = {(c or "").strip().lower() for c in (candidate_emails or []) if (c or "").strip()}
    bare_mid = re.sub(r'[\r\n"]', "", str(message_id or "")).strip().strip("<>")
    if not email_account or not candidates or not bare_mid or "@" not in bare_mid:
        return None
    if not frappe.db.exists("Email Account", email_account):
        return None

    acc = frappe.get_doc("Email Account", email_account)
    password = acc.get_password("password", raise_exception=False)
    inbox_id = (acc.email_id or "").strip().lower()
    if not password or not acc.email_server or not inbox_id:
        return None

    port = int(acc.incoming_port or (993 if acc.use_ssl else 143))
    conn = None
    try:
        conn = imaplib.IMAP4_SSL(acc.email_server, port) if acc.use_ssl else imaplib.IMAP4(acc.email_server, port)
        conn.login(acc.email_id, password)
        conn.select("INBOX", readonly=True)

        matched_ids = []
        for cand_mid in (f"<{bare_mid}>", bare_mid):
            typ, data = conn.search(None, "HEADER", "Message-ID", f'"{cand_mid}"')
            if typ == "OK" and data and data[0]:
                matched_ids = data[0].split()
                break
        if not matched_ids:
            return None

        typ, msg_data = conn.fetch(
            matched_ids[-1],
            "(BODY.PEEK[HEADER.FIELDS (X-Forwarded-For Resent-From)])",
        )
        if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
            return None

        hdr_msg = email_mod.message_from_bytes(msg_data[0][1])
        # Gmail sets: X-Forwarded-For: <source_gmail> <destination_inbox>
        for raw_val in hdr_msg.get_all("X-Forwarded-For") or []:
            addrs = [
                a.strip().lower()
                for a in re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", str(raw_val))
            ]
            if not addrs:
                continue
            src_addr = addrs[0]
            if src_addr != inbox_id and src_addr in candidates:
                return src_addr

        for raw_val in hdr_msg.get_all("Resent-From") or []:
            for a in re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", str(raw_val)):
                src_addr = a.strip().lower()
                if src_addr != inbox_id and src_addr in candidates:
                    return src_addr
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass
    return None


def _resolve_company_for_message(
    msg,
    outer_email,
    inbox_company,
    forwarder_map,
    inbox_forwarders,
    is_shared,
    company_filter=None,
    email_account=None,
):
    """Resolve `(eff_company, sender_trusted, skip_msg)` for an incoming email.

    Priority:
      1. Catch-all inbound recipient alias (`<slug>@in.domain`).
      2. 1:1 authorised forwarder email lookup (`outer_email -> company`).
      3. Verified auto-forward header (`X-Forwarded-For` / `Resent-From` via IMAP peek)
         when `recipients`/`cc` contains a trusted forwarder email.
      4. Dedicated single-company inbox fallback (preserves existing allowlist behavior).
         Shared inboxes fail closed when no alias or authorised forwarder matches.
    """
    alias_fg = _resolve_inbound_group_for_message(msg)
    if alias_fg and alias_fg.primary_company:
        eff_company = alias_fg.primary_company
        if company_filter and eff_company != company_filter:
            return eff_company, False, True
        eff_forwarders = (
            _get_company_forwarders(eff_company)
            if eff_company != inbox_company
            else inbox_forwarders
        )
        sender_trusted = (not eff_forwarders) or (outer_email in eff_forwarders)
        return eff_company, sender_trusted, False

    if outer_email and outer_email in forwarder_map:
        fwd_company = forwarder_map[outer_email]
        if fwd_company is None:
            # Ambiguous 1:many conflict detected -> fail closed
            return inbox_company, False, False
        if company_filter and fwd_company != company_filter:
            return fwd_company, False, True
        return fwd_company, True, False

    # Check if this is an auto-forwarded email from a trusted forwarder listed in recipients/cc
    recipient_emails = _extract_recipient_emails(msg)
    if recipient_emails and email_account:
        if is_shared:
            candidates = [
                e for e in recipient_emails
                if e in forwarder_map and forwarder_map[e] is not None
            ]
        else:
            inbox_fwd_set = {e.lower() for e in (inbox_forwarders or [])}
            candidates = [
                e for e in recipient_emails
                if (e in inbox_fwd_set) or (forwarder_map.get(e) == inbox_company)
            ]
        if candidates:
            verified_fwd = _verify_autoforward_header_via_imap(
                email_account=email_account,
                message_id=msg.get("message_id"),
                candidate_emails=candidates,
            )
            if verified_fwd:
                fwd_company = forwarder_map.get(verified_fwd) or inbox_company
                if company_filter and fwd_company != company_filter:
                    return fwd_company, False, True
                return fwd_company, True, False

    if is_shared:
        # Fail closed on shared inbox for unknown / unauthorized senders
        return inbox_company, False, False

    sender_trusted = (not inbox_forwarders) or (outer_email in inbox_forwarders)
    return inbox_company, sender_trusted, False


def _resolve_account_by_suffix(company, suffix, rules=None):
    """Resolve a 4-digit bank account / debit card / credit card suffix to a leaf Account.

    Priority:
      1. Statement Email Rule.account_mappings (rule-specific overrides)
      2. Account.account_number ending with suffix (digits-only comparison)
      3. Account.card_last4_aliases (comma/space/semicolon-separated tokens)
    Returns None if no match is found (never falls back blindly to another account).
    """
    suf = re.sub(r"\D", "", str(suffix or ""))[-4:]
    if len(suf) != 4:
        return None

    for rl in (rules or []):
        mappings = rl.get("account_mappings") or ""
        for ml in str(mappings).splitlines():
            trimmed = ml.strip()
            if not trimmed or trimmed.startswith("#") or "=" not in trimmed:
                continue
            lhs, rhs = trimmed.split("=", 1)
            lhs_digits = re.sub(r"\D", "", lhs)
            if lhs_digits.endswith(suf):
                acct = rhs.split("|")[0].strip()
                if acct and acct.upper() != "SKIP":
                    if not company or frappe.db.exists("Account", {"name": acct, "company": company, "is_group": 0, "disabled": 0}):
                        return acct

    if not company:
        return None

    has_alias_col = frappe.db.has_column("Account", "card_last4_aliases")
    fields = ["name", "account_number"] + (["card_last4_aliases"] if has_alias_col else [])
    accts = frappe.get_all(
        "Account",
        filters={"company": company, "is_group": 0, "disabled": 0},
        fields=fields,
    )
    for a in accts:
        acct_no_digits = re.sub(r"\D", "", str(a.get("account_number") or ""))
        if acct_no_digits and acct_no_digits.endswith(suf):
            return a.get("name")

    if has_alias_col:
        for a in accts:
            raw_aliases = str(a.get("card_last4_aliases") or "")
            if not raw_aliases.strip():
                continue
            for tok in re.split(r"[,;\s]+", raw_aliases):
                tok_digits = re.sub(r"\D", "", tok)
                if tok_digits and (tok_digits == suf or tok_digits.endswith(suf)):
                    return a.get("name")

    return None


def _resolve_company_inboxes(company=None):
    """Return list of (company, email_account_name) pairs to poll."""
    pairs = []
    seen = set()
    if company:
        inbox = get_company_inbox_name(company)
        if frappe.db.exists("Email Account", {"name": inbox, "enable_incoming": 1}):
            pairs.append((company, inbox))
            seen.add(inbox)
        settings = get_group_settings_for_company(company)
        fallback = getattr(settings, "statement_email_account", None) if settings else None
        if fallback and fallback not in seen and frappe.db.exists("Email Account", {"name": fallback, "enable_incoming": 1}):
            pairs.append((company, fallback))
            seen.add(fallback)
        return pairs

    for ea in frappe.get_all("Email Account", filters={"enable_incoming": 1, "name": ["like", f"{INBOX_PREFIX}%"]}, pluck="name"):
        comp = ea[len(INBOX_PREFIX):].strip()
        if comp and ea not in seen:
            pairs.append((comp, ea))
            seen.add(ea)

    groups = get_all_active_family_groups()
    if groups:
        for fg in groups:
            primary = fg.primary_company
            fallback = fg.statement_email_account
            if primary and fallback and fallback not in seen and frappe.db.exists("Email Account", {"name": fallback, "enable_incoming": 1}):
                pairs.append((primary, fallback))
                seen.add(fallback)
    else:
        settings = get_group_settings_for_company()
        primary = getattr(settings, "primary_company", None)
        fallback = getattr(settings, "statement_email_account", None)
        if primary and fallback and fallback not in seen and frappe.db.exists("Email Account", {"name": fallback, "enable_incoming": 1}):
            pairs.append((primary, fallback))
    return pairs


_NOISE_SENDERS = {
    "no-reply@accounts.google.com",
    "no-reply@google.com",
    "forwarding-noreply@google.com",
}


def _handle_sbi_unipay_message(msg, inbox_company, rules, outer_email, subj_txt, mid):
    """Handle single or bulk (.eml-attached) SBI UniPay / BBPS bill payment emails.

    Maps From (SBI Faisal / Saba / Ibbu) and To (exact CC account, using statement dues to
    disambiguate multi-card banks) and skips Failure notifications.
    Returns True if processed and logged, else False.
    """
    import json
    from family_erp.api.planning import get_credit_card_cycles
    from family_erp.tasks.parsers.sbi_unipay import (
        is_sbi_unipay_message,
        match_unipay_from_account,
        match_unipay_to_account,
        parse_sbi_unipay_attachments,
    )

    body_txt = msg.get("html_content") or msg.get("body") or msg.get("html") or msg.get("text") or ""
    atts = msg.get("attachments") or []
    if not is_sbi_unipay_message(subject=subj_txt, from_address=outer_email, body=body_txt, attachments=atts):
        return False

    received_date = str(msg.get("received_on") or "")[:10]
    success_items, failed_items = parse_sbi_unipay_attachments(
        atts,
        outer_subject=subj_txt,
        outer_from=outer_email,
        received_on=received_date,
        body=body_txt,
    )
    if not success_items and not failed_items:
        return False

    bank_accounts = frappe.get_all(
        "Account",
        filters={"company": inbox_company, "is_group": 0, "disabled": 0, "account_type": "Bank"},
        fields=["name", "account_name"],
    )
    try:
        from_map = json.loads(frappe.db.get_default(f"family_unipay_from_map::{inbox_company}") or "{}")
    except Exception:
        from_map = {}
    if not isinstance(from_map, dict):
        from_map = {}
    # Enrich dynamically from active Family Group Members (user email & display name -> matching SBI account)
    try:
        fg_settings = get_group_settings_for_company(inbox_company)
        for mb in (getattr(fg_settings, "members", None) or []):
            if mb.status != "Active":
                continue
            disp = (mb.display_name or "").strip()
            tokens = [t.lower() for t in disp.split() if len(t) >= 3]
            if not tokens:
                continue
            matched_bank = None
            for tok in tokens:
                matched_bank = next(
                    (a["name"] for a in bank_accounts if "sbi" in (a.get("name") or "").lower() and tok in (a.get("name") or "").lower()),
                    None,
                )
                if matched_bank:
                    if mb.user:
                        from_map.setdefault(mb.user.strip().lower(), matched_bank)
                    from_map.setdefault(tok, matched_bank)
                    break
    except Exception:
        pass
    try:
        biller_map = json.loads(frappe.db.get_default(f"family_unipay_biller_map::{inbox_company}") or "{}")
    except Exception:
        biller_map = {}
    cc_cards = (get_credit_card_cycles(company=inbox_company) or {}).get("cards") or []

    staged = []
    skipped = 0
    seen_occ = {}
    matched_from = []
    unmatched_notes = []

    for idx, it in enumerate(success_items, start=1):
        from_acct = match_unipay_from_account(
            bank_accounts,
            recipient_email=it.get("recipient_email") or _extract_bare_email(msg.get("recipients")),
            outer_subject=subj_txt,
            outer_from=outer_email,
            custom_map=from_map,
        )
        to_acct, to_reason = match_unipay_to_account(
            it.get("biller_name") or "",
            it.get("amount") or 0.0,
            cc_cards,
            custom_biller_map=biller_map,
        )
        if from_acct and from_acct not in matched_from:
            matched_from.append(from_acct)
        if not from_acct:
            unmatched_notes.append(f"Row {idx}: unmatched SBI source account")
        if not to_acct:
            unmatched_notes.append(f"Row {idx}: {to_reason}")

        dup_why = ""
        if from_acct:
            base_rh = _compute_row_hash(from_acct, it, occurrence=1)
            occ = seen_occ.get(base_rh, 0) + 1
            seen_occ[base_rh] = occ
            rh = _compute_row_hash(from_acct, it, occurrence=occ)
            dup_why = _duplicate_reason(from_acct, it, rh, occurrence=occ, company=inbox_company)
        else:
            rh = _compute_row_hash("", it, occurrence=idx)

        if dup_why:
            skipped += 1
        base_note = f"Alert: SBI UniPay ({it['biller_name']}) | {to_reason}"
        staged.append({
            "line_no": idx,
            "tx_date": it["tx_date"],
            "tx_type": "Transfer",
            "orig_tx_type": "Expense",
            "amount": it["amount"],
            "narration": it["narration"],
            "target_account": from_acct or None,
            "suggested_account": to_acct or "",
            "reference_no": it["reference_no"],
            "row_hash": rh,
            "stage_status": "Duplicate" if dup_why else "Pending",
            "notes": _merge_row_note(base_note, dup_why),
        })

    err_parts = list(unmatched_notes)
    if failed_items:
        f_refs = ", ".join(x.get("reference_no") or f"₹{x.get('amount')}" for x in failed_items)
        err_parts.append(f"Skipped {len(failed_items)} failed notification(s): {f_refs}")

    if not staged:
        status = "Ignored"
    elif skipped == len(staged):
        status = "Imported"
    elif matched_from:
        status = "Parsed"
    else:
        status = "Unmatched"

    u_log = frappe.get_doc({
        "doctype": "Email Statement Log",
        "message_id": mid,
        "received_on": msg.get("received_on"),
        "from_address": (msg.get("from_address") or "").strip(),
        "subject": subj_txt,
        "company": inbox_company,
        "target_account": matched_from[0] if matched_from else None,
        "status": status,
        "error_log": " | ".join(err_parts)[:500],
        "rows_parsed": len(staged),
        "rows_skipped": skipped,
        "staged_rows": staged,
    })
    u_log.insert(ignore_permissions=True)
    return True


def _handle_hdfc_billpay_message(msg, inbox_company, rules, outer_email, subj_txt, mid):
    """Handle HDFC Bank BillPay / SmartPay (hdfcbankbillpay@billdesk.in) success notifications.

    Resolves both source (Debit Card last 4) and destination (Credit Card last 4)
    deterministically via `_resolve_account_by_suffix`. Declined/scheduled/setup alerts
    are logged as ignored (0 rows) so they never pollute pending review.
    Returns True if handled, else False.
    """
    from family_erp.tasks.parsers.hdfc_billpay import is_hdfc_billpay_message, parse_hdfc_billpay_email

    body_txt = msg.get("html_content") or msg.get("body") or msg.get("html") or msg.get("text") or ""
    if not is_hdfc_billpay_message(subject=subj_txt, from_address=outer_email, body=body_txt):
        return False

    received_date = str(msg.get("received_on") or "")[:10]
    parsed = parse_hdfc_billpay_email(subject=subj_txt, body=body_txt, received_on=received_date)
    if not parsed:
        # Declined / scheduled / new-biller / bill-presented notice -> record cleanly without staging rows
        ign = frappe.get_doc({
            "doctype": "Email Statement Log",
            "message_id": mid,
            "received_on": msg.get("received_on"),
            "from_address": (msg.get("from_address") or "").strip(),
            "subject": subj_txt,
            "company": inbox_company,
            "status": "Imported",
            "rows_parsed": 0,
            "rows_skipped": 1,
            "error_log": "HDFC BillPay non-success notification skipped (declined/scheduled/info).",
        })
        ign.insert(ignore_permissions=True)
        return True

    from_acct = _resolve_account_by_suffix(inbox_company, parsed.get("source_last4"), rules=rules) if parsed.get("source_last4") else None
    to_acct = _resolve_account_by_suffix(inbox_company, parsed.get("dest_last4"), rules=rules) if parsed.get("dest_last4") else None

    rh = _compute_row_hash(from_acct or "", parsed, occurrence=1)
    dup_why = _duplicate_reason(from_acct or "", parsed, rh, occurrence=1, company=inbox_company)
    notes = f"Alert: HDFC BillPay ({parsed.get('biller_name') or ''})"
    if not from_acct:
        notes += f" | unmatched debit card XX{parsed.get('source_last4')}"
    if not to_acct:
        notes += f" | unmatched CC XX{parsed.get('dest_last4')}"

    staged_row = {
        "line_no": 1,
        "tx_date": parsed["tx_date"],
        "tx_type": "Transfer",
        "orig_tx_type": "Transfer",
        "amount": parsed["amount"],
        "narration": parsed["narration"],
        "reference_no": parsed["reference_no"],
        "target_account": from_acct or "",
        "suggested_account": to_acct or "",
        "stage_status": "Duplicate" if dup_why else "Pending",
        "notes": (_merge_row_note(notes, dup_why) if dup_why else notes)[:250],
        "row_hash": rh,
    }
    log_doc = frappe.get_doc({
        "doctype": "Email Statement Log",
        "message_id": mid,
        "received_on": msg.get("received_on"),
        "from_address": (msg.get("from_address") or "").strip(),
        "subject": subj_txt,
        "company": inbox_company,
        "target_account": from_acct or None,
        "status": "Parsed" if (from_acct and to_acct and not dup_why) else ("Imported" if dup_why else "Unmatched"),
        "rows_parsed": 1,
        "rows_skipped": 1 if dup_why else 0,
        "staged_rows": [staged_row],
    })
    log_doc.insert(ignore_permissions=True)
    return True


def _handle_alert_message(msg, inbox_company, rules, outer_email, subj_txt, mid):
    """Handle attachment-free GyFTR, tx alert, and balance alert emails.

    Returns True if the message was processed and logged, else False.
    """
    import json

    has_statement_att = any(
        os.path.splitext(str((a or {}).get("filename") or ""))[1].lower() in ALLOWED_STATEMENT_EXTS
        for a in (msg.get("attachments") or [])
    )
    if has_statement_att:
        return False

    body_txt = msg.get("html_content") or msg.get("body") or msg.get("html") or msg.get("text") or ""
    subj_low = subj_txt.lower()
    body_low = body_txt.lower()
    is_cc_tx_alert = (
        "credit card transaction alert" in subj_low
        or ("were spent on your" in body_low and "credit card" in body_low and "gift voucher" not in subj_low)
    )
    is_gyftr_email = (not is_cc_tx_alert) and (
        "gyftr" in outer_email
        or "gyftr" in subj_low
        or ("gifts@gyftr.com" in body_low)
        or ("gyftr via hdfc" in body_low)
        or ("gift voucher from au rewardz" in subj_low)
        or ("aubankrewardz@brandvouchers.aubank.in" in body_low)
        or ("aubankrewardz" in outer_email)
    )
    if is_gyftr_email:
        from family_erp.tasks.parsers.gyftr import parse_gyftr_email_vouchers
        g_vouchers = parse_gyftr_email_vouchers(
            subject=subj_txt,
            body=body_txt,
            tx_date=str(msg.get("received_on") or "")[:10],
        )
        if g_vouchers:
            cfg_raw = frappe.db.get_default(f"family_gyftr_config::{inbox_company}") or "{}"
            try:
                cfg = json.loads(cfg_raw)
            except Exception as exc:
                frappe.logger("family_erp").warning(f"Invalid GyFTR config JSON for {inbox_company}: {exc}")
                cfg = {}
            v_acct = cfg.get("voucher_account") or frappe.db.get_value(
                "Account", {"company": inbox_company, "is_group": 0, "name": ["like", "%Gyftr%"]}, "name"
            )
            seen_g = {}
            staged_g = []
            skipped_g = 0
            for g_idx, g_parsed in enumerate(g_vouchers, start=1):
                base_rh = _compute_row_hash(v_acct or "", g_parsed, occurrence=1)
                occ = seen_g.get(base_rh, 0) + 1
                seen_g[base_rh] = occ
                rh = _compute_row_hash(v_acct or "", g_parsed, occurrence=occ)
                dup_why = _duplicate_reason(v_acct or "", g_parsed, rh, occurrence=occ, company=inbox_company)
                suggested_g = ""
                rule_note = ""
                is_amazon_voucher = "amazon" in (g_parsed.get("brand") or "").lower()
                if not dup_why and not is_amazon_voucher:
                    g_res = evaluate_rules(
                        {
                            "transaction_type": "Expense",
                            "description": g_parsed.get("narration") or "",
                            "amount": flt(g_parsed.get("amount_paid")),
                            "source_account": v_acct or "",
                            "destination_account": "",
                            "notes": g_parsed.get("narration") or "",
                            "tags": [],
                        },
                        company=inbox_company,
                    )
                    g_mut = g_res.get("payload") or {}
                    suggested_g = (g_mut.get("destination_account") or "").strip()
                    g_titles = ", ".join(r.get("title") or r.get("rule_name") or "" for r in (g_res.get("matched_rules") or []))
                    if g_titles:
                        rule_note = f"Rule: {g_titles}"
                if dup_why:
                    skipped_g += 1
                base_note = f"GyFTR auto-parsed (Face ₹{g_parsed.get('face_value')}, Disc ₹{g_parsed.get('discount')})"
                final_note = _merge_row_note(base_note, dup_why or rule_note)
                staged_g.append({
                    "line_no": g_idx,
                    "tx_date": g_parsed.get("tx_date"),
                    "tx_type": "Expense",
                    "orig_tx_type": "Expense",
                    "amount": g_parsed.get("amount_paid"),
                    "narration": g_parsed.get("narration"),
                    "target_account": v_acct,
                    "suggested_account": suggested_g,
                    "reference_no": g_parsed.get("reference_no"),
                    "row_hash": rh,
                    "stage_status": "Duplicate" if dup_why else "Pending",
                    "notes": final_note,
                })
            g_log = frappe.get_doc({
                "doctype": "Email Statement Log",
                "message_id": mid,
                "received_on": msg.get("received_on"),
                "from_address": (msg.get("from_address") or "").strip(),
                "subject": subj_txt,
                "company": inbox_company,
                "target_account": v_acct,
                "status": "Parsed",
                "rows_parsed": len(staged_g),
                "rows_skipped": skipped_g,
                "staged_rows": staged_g,
            })
            g_log.insert(ignore_permissions=True)
            return True

    from family_erp.tasks.parsers.tx_alerts import parse_balance_alert_emails, parse_tx_alert_emails

    # Prefer full HTML content: Frappe's text_content omits bodies of forwarded rfc822 alerts
    full_body = msg.get("html_content") or msg.get("body") or msg.get("html") or msg.get("text") or ""
    received_date = str(msg.get("received_on") or "")[:10]
    a_items = parse_tx_alert_emails(
        subject=subj_txt,
        body=full_body,
        from_address=outer_email,
        received_on=received_date,
    )
    if a_items:
        staged_a = []
        skipped_a = 0
        seen_a = {}
        matched_accts = []
        unmatched_sufs = []
        for a_idx, a_parsed in enumerate(a_items, start=1):
            suf = a_parsed.get("account_suffix") or ""
            t_acct = _resolve_account_by_suffix(inbox_company, suf, rules=rules)
            if t_acct:
                if t_acct not in matched_accts:
                    matched_accts.append(t_acct)
                base_rh = _compute_row_hash(t_acct, a_parsed, occurrence=1)
                occ = seen_a.get(base_rh, 0) + 1
                seen_a[base_rh] = occ
                rh = _compute_row_hash(t_acct, a_parsed, occurrence=occ)
                dup_why = _duplicate_reason(t_acct, a_parsed, rh, occurrence=occ, company=inbox_company)
                if dup_why:
                    skipped_a += 1
                stage_status = "Duplicate" if dup_why else "Pending"
                tx_time = (a_parsed.get("tx_time") or "").strip()
                time_tag = f" [Time: {tx_time}]" if tx_time else ""
                note_txt = dup_why or f"Alert: {outer_email}" + (f" [Ref: {a_parsed['reference_no']}]" if a_parsed.get("reference_no") else "") + time_tag
            else:
                if suf and suf not in unmatched_sufs:
                    unmatched_sufs.append(suf)
                rh = _compute_row_hash("", a_parsed, occurrence=a_idx)
                stage_status = "Pending"
                note_txt = f"Unmatched account/card suffix XX{suf or '????'} — set Account Number or Card/Add-on Aliases"
            staged_a.append({
                "line_no": a_idx,
                "tx_date": a_parsed["tx_date"],
                "tx_type": a_parsed["tx_type"],
                "orig_tx_type": a_parsed["tx_type"],
                "amount": a_parsed["amount"],
                "narration": a_parsed["narration"],
                "target_account": t_acct,
                "reference_no": a_parsed["reference_no"],
                "row_hash": rh,
                "stage_status": stage_status,
                "notes": note_txt,
            })
        primary_acct = matched_accts[0] if matched_accts else None
        log_status = "Parsed" if matched_accts else "Unmatched"
        err_txt = f"Unmatched suffixes: {', '.join('XX' + s for s in unmatched_sufs)}" if unmatched_sufs else ""
        a_log = frappe.get_doc({
            "doctype": "Email Statement Log",
            "message_id": mid,
            "received_on": msg.get("received_on"),
            "from_address": (msg.get("from_address") or "").strip(),
            "subject": subj_txt,
            "company": inbox_company,
            "target_account": primary_acct,
            "status": log_status,
            "error_log": err_txt,
            "rows_parsed": len(staged_a),
            "rows_skipped": skipped_a,
            "staged_rows": staged_a,
        })
        a_log.insert(ignore_permissions=True)
        return True

    # Balance-only alert snapshots (when not already staged as tx alerts)
    b_items = parse_balance_alert_emails(
        subject=subj_txt,
        body=full_body,
        received_on=received_date,
    )
    if b_items:
        matched_accts = []
        unmatched_sufs = []
        summaries = []
        last_meta = None
        for b_parsed in b_items:
            suf = b_parsed.get("account_suffix") or ""
            bal_val = round(flt(b_parsed.get("balance") or 0), 2)
            as_on = b_parsed.get("as_on") or received_date
            t_acct = _resolve_account_by_suffix(inbox_company, suf, rules=rules)
            meta = {
                "live_balance": bal_val,
                "as_on": as_on,
                "received_date": received_date,
                "account_suffix": suf,
                "captured_on": str(frappe.utils.now_datetime()),
                "source_kind": "balance_alert",
            }
            if t_acct:
                if t_acct not in matched_accts:
                    matched_accts.append(t_acct)

                def _update_live_bal(existing_meta, _meta=meta):
                    if isinstance(existing_meta, dict) and existing_meta.get("as_on"):
                        cur_key = (str(existing_meta.get("as_on") or ""), str(existing_meta.get("received_date") or ""))
                        new_key = (str(_meta.get("as_on") or ""), str(_meta.get("received_date") or ""))
                        if new_key < cur_key:
                            return existing_meta
                    return _meta

                stored_meta = locked_update_default_json(f"family_acct_live_bal::{t_acct}", _update_live_bal, default=dict)
                last_meta = stored_meta
                summaries.append(f"{t_acct} (XX{suf}): ₹{bal_val:,.2f} as on {as_on}")
            else:
                if suf and suf not in unmatched_sufs:
                    unmatched_sufs.append(suf)
                summaries.append(f"Unmatched XX{suf}: ₹{bal_val:,.2f} as on {as_on}")
        primary_acct = matched_accts[0] if matched_accts else None
        log_status = "Parsed" if matched_accts else "Unmatched"
        note_parts = [f"Balance alert: {'; '.join(summaries)}"]
        if unmatched_sufs:
            note_parts.append(f"Unmatched suffixes: {', '.join('XX' + s for s in unmatched_sufs)}")
        b_log = frappe.get_doc({
            "doctype": "Email Statement Log",
            "message_id": mid,
            "received_on": msg.get("received_on"),
            "from_address": (msg.get("from_address") or "").strip(),
            "subject": subj_txt,
            "company": inbox_company,
            "target_account": primary_acct,
            "status": log_status,
            "error_log": " | ".join(note_parts),
            "rows_parsed": 0,
            "rows_skipped": 0,
        })
        b_log.insert(ignore_permissions=True)
        if last_meta:
            frappe.db.set_default(f"family_stmt_live_bal::{b_log.name}", json.dumps(last_meta))
        return True

    return False


def _auto_import_matched_alert_log(log_name):
    """Auto-import Pending rows from a newly polled alert log that matched a rule and pass dup check."""
    if not log_name or not frappe.db.exists("Email Statement Log", log_name):
        return 0
    log_doc = frappe.get_doc("Email Statement Log", log_name)
    if log_doc.status not in ("Parsed", "Partial"):
        return 0
    imported = 0
    changed_any = False
    for idx, row in enumerate(log_doc.staged_rows or [], start=1):
        if row.stage_status != "Pending":
            continue
        tgt = (row.target_account or log_doc.target_account or "").strip()
        cat = (row.suggested_account or "").strip()
        notes = row.notes or ""
        if not tgt or not cat:
            continue
        if "uncategorized" in cat.lower() or "general expense" in cat.lower():
            continue
        if "Rule:" not in notes and not notes.startswith(("Alert: SBI UniPay", "Alert: HDFC BillPay")):
            continue
        if _has_possible_je_match(
            log_doc.company,
            row.tx_date,
            row.amount,
            getattr(row, "reference_no", ""),
            target_account=tgt,
        ):
            continue
        sp = f"auto_alert_imp_{idx}"
        try:
            frappe.db.savepoint(sp)
            ref_doctype, ref_name = _create_ledger_entry_for_row(log_doc, row)
            if ref_doctype in ("Skipped", "Unmatched"):
                frappe.db.rollback(save_point=sp)
                continue
            row.db_set(
                {
                    "stage_status": "Imported",
                    "imported_reference": f"{ref_doctype}: {ref_name}",
                    "notes": _merge_row_note(row.notes, "Auto-imported")[:500],
                },
                update_modified=False,
            )
            imported += 1
            changed_any = True
        except Exception as exc:
            frappe.db.rollback(save_point=sp)
            frappe.log_error(
                title=f"Alert auto-import failed: {log_name}",
                message=f"{exc}\n{frappe.get_traceback()}",
            )
    if changed_any:
        log_doc.reload()
        total = len(log_doc.staged_rows or [])
        imp_cnt = sum(1 for r in log_doc.staged_rows if r.stage_status == "Imported")
        skip_cnt = sum(1 for r in log_doc.staged_rows if r.stage_status in ("Skipped", "Duplicate"))
        pend_cnt = sum(1 for r in log_doc.staged_rows if r.stage_status in ("Pending", "Error"))
        new_status = "Imported" if (total and pend_cnt == 0 and imp_cnt > 0) else ("Partial" if imp_cnt > 0 else log_doc.status)
        frappe.db.set_value(
            "Email Statement Log",
            log_doc.name,
            {"status": new_status, "rows_imported": imp_cnt, "rows_skipped": skip_cnt},
            update_modified=False,
        )
    return imported


def poll_and_import_alerts(company=None):
    """Daily poller for attachment-free alert emails (GyFTR, tx alerts, balance alerts)."""
    inboxes = _resolve_company_inboxes(company=company)
    if not inboxes:
        return 0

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
            "default_counter_account", "auto_import", "account_mappings"
        ],
        order_by="priority asc, name asc"
    )

    processed = 0
    forwarder_map = _build_forwarder_company_map()
    for inbox_company, email_account in inboxes:
        rules = [r for r in all_rules if not inbox_company or r.get("company") == inbox_company]
        forwarders = _get_company_forwarders(inbox_company)
        is_shared = _is_shared_email_account(email_account)
        for idx, msg in enumerate(_fetch_unread_statement_messages(email_account=email_account, include_attachments=False), start=1):
            mid = (msg.get("message_id") or "").strip()
            if not mid or frappe.db.exists("Email Statement Log", {"message_id": mid}):
                continue
            if msg.get("attachments"):
                continue

            sp_name = f"poll_alert_msg_{idx}"
            try:
                frappe.db.savepoint(sp_name)
                outer_email = _extract_bare_email(msg.get("from_address"))
                if outer_email in _NOISE_SENDERS:
                    continue
                eff_company, sender_trusted, skip_msg = _resolve_company_for_message(
                    msg=msg,
                    outer_email=outer_email,
                    inbox_company=inbox_company,
                    forwarder_map=forwarder_map,
                    inbox_forwarders=forwarders,
                    is_shared=is_shared,
                    company_filter=company,
                    email_account=email_account,
                )
                if skip_msg or not sender_trusted:
                    continue
                eff_rules = (
                    rules
                    if eff_company == inbox_company
                    else [r for r in all_rules if r.get("company") == eff_company]
                )
                if eff_rules and _match_rule(eff_rules, msg):
                    continue
                subj_txt = (msg.get("subject") or "").strip()
                handled = False
                if _handle_sbi_unipay_message(msg, eff_company, eff_rules, outer_email, subj_txt, mid):
                    handled = True
                elif _handle_hdfc_billpay_message(msg, eff_company, eff_rules, outer_email, subj_txt, mid):
                    handled = True
                elif _handle_alert_message(msg, eff_company, eff_rules, outer_email, subj_txt, mid):
                    handled = True
                if handled:
                    processed += 1
                    new_log = frappe.db.get_value("Email Statement Log", {"message_id": mid}, "name")
                    if new_log:
                        _auto_import_matched_alert_log(new_log)
            except Exception as exc:
                frappe.db.rollback(save_point=sp_name)
                frappe.log_error(
                    title=f"Alert poll failed: {mid[:80]}",
                    message=f"{exc}\n{frappe.get_traceback()}"
                )
                continue
    return processed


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
            "default_counter_account", "auto_import", "account_mappings"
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
    forwarder_map = _build_forwarder_company_map()
    for inbox_company, email_account in inboxes:
        rules = [r for r in all_rules if not inbox_company or r.get("company") == inbox_company]
        is_shared = _is_shared_email_account(email_account)
        if not rules and not is_shared:
            continue
        forwarders = _get_company_forwarders(inbox_company)
        if not is_shared and not forwarders and inbox_company not in warned_no_forwarders:
            warned_no_forwarders.add(inbox_company)
            frappe.log_error(
                title=f"Statement poll warning: {inbox_company}",
                message=f"No forwarders configured for company {inbox_company}; running in permissive mode.",
            )
        for idx, msg in enumerate(_fetch_unread_statement_messages(email_account=email_account, include_attachments=True), start=1):
            mid = (msg.get("message_id") or "").strip()
            if not mid or frappe.db.exists("Email Statement Log", {"message_id": mid}):
                continue

            sp_name = f"poll_stmt_msg_{idx}"
            try:
                frappe.db.savepoint(sp_name)
                outer_email = _extract_bare_email(msg.get("from_address"))
                if outer_email in _NOISE_SENDERS:
                    continue
                eff_company, sender_trusted, skip_msg = _resolve_company_for_message(
                    msg=msg,
                    outer_email=outer_email,
                    inbox_company=inbox_company,
                    forwarder_map=forwarder_map,
                    inbox_forwarders=forwarders,
                    is_shared=is_shared,
                    company_filter=company,
                    email_account=email_account,
                )
                if skip_msg:
                    continue
                eff_rules = (
                    rules
                    if eff_company == inbox_company
                    else [r for r in all_rules if r.get("company") == eff_company]
                )
                subj_txt = (msg.get("subject") or "").strip()
                if not sender_trusted:
                    matched = None
                else:
                    matched = _match_rule(eff_rules, msg)

                if sender_trusted and (not matched):
                    if _handle_sbi_unipay_message(msg, eff_company, eff_rules, outer_email, subj_txt, mid):
                        processed += 1
                        new_log = frappe.db.get_value("Email Statement Log", {"message_id": mid}, "name")
                        if new_log:
                            _auto_import_matched_alert_log(new_log)
                        continue
                    if _handle_hdfc_billpay_message(msg, eff_company, eff_rules, outer_email, subj_txt, mid):
                        processed += 1
                        new_log = frappe.db.get_value("Email Statement Log", {"message_id": mid}, "name")
                        if new_log:
                            _auto_import_matched_alert_log(new_log)
                        continue
                    if _handle_alert_message(msg, eff_company, eff_rules, outer_email, subj_txt, mid):
                        processed += 1
                        new_log = frappe.db.get_value("Email Statement Log", {"message_id": mid}, "name")
                        if new_log:
                            _auto_import_matched_alert_log(new_log)
                        continue
                if sender_trusted:
                    matched_atts = _pick_matching_attachments(msg.get("attachments") or [], matched)
                else:
                    matched_atts = []

                if len(matched_atts) > 1 and matched:
                    for att in matched_atts:
                        att_name = os.path.basename(str(att.get("filename") or "")).strip()
                        sub_mid = f"{mid}::{att_name}"
                        if frappe.db.exists("Email Statement Log", {"message_id": sub_mid}):
                            continue
                        sub_target = _resolve_target_account_for_filename(matched["company"], att_name, matched)
                        fdoc = _save_private_attachment(att_name, att["content"])
                        log_doc = frappe.get_doc({
                            "doctype": "Email Statement Log",
                            "message_id": sub_mid,
                            "received_on": msg.get("received_on"),
                            "from_address": (msg.get("from_address") or "").strip(),
                            "subject": f"{subj_txt} - {att_name}" if subj_txt else att_name,
                            "statement_rule": matched["name"],
                            "company": matched["company"],
                            "target_account": sub_target,
                            "attachment_file": fdoc.file_url,
                            "file_hash": hashlib.sha256(att["content"]).hexdigest(),
                            "status": "Fetched",
                            "error_log": "",
                        })
                        log_doc.insert(ignore_permissions=True)
                        parse_statement_log(log_doc.name)
                        processed += 1
                    continue

                att = matched_atts[0] if matched_atts else None
                tgt_account = (
                    _resolve_target_account_for_filename(matched["company"], att.get("filename"), matched)
                    if (matched and att)
                    else (matched["target_account"] if matched else None)
                )
                log_doc = frappe.get_doc({
                    "doctype": "Email Statement Log",
                    "message_id": mid,
                    "received_on": msg.get("received_on"),
                    "from_address": (msg.get("from_address") or "").strip(),
                    "subject": subj_txt,
                    "statement_rule": matched["name"] if matched else None,
                    "company": matched["company"] if matched else eff_company,
                    "target_account": tgt_account,
                    "status": "Fetched" if matched else "Unmatched",
                    "error_log": "" if sender_trusted else "Sender not trusted",
                })

                if sender_trusted and att:
                    att_ext = os.path.splitext(str(att.get("filename") or ""))[1].lower()
                    if att_ext in ALLOWED_STATEMENT_EXTS:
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


def _preserve_note_prefixes(existing_note):
    """Return sticky marker prefixes (e.g. 'Alert: ...' or 'GyFTR ...') that must survive reparsing."""
    parts = [p.strip() for p in str(existing_note or "").split(" | ") if p.strip()]
    return [p for p in parts if p.startswith("Alert:") or p.startswith("GyFTR ")]


def _merge_row_note(existing_note, new_note):
    """Merge a rule/refund/contra note while keeping sticky Alert:/GyFTR prefixes first."""
    kept = _preserve_note_prefixes(existing_note)
    new_clean = (new_note or "").strip()
    if new_clean:
        for p in (x.strip() for x in new_clean.split(" | ") if x.strip()):
            if p not in kept:
                kept.append(p)
    return " | ".join(kept)[:250]


def _split_ref_tokens(ref_no):
    """Return unique non-empty reference tokens from a single or comma/semicolon-separated ref_no."""
    out = []
    seen = set()
    for part in re.split(r"[,;\n]+", str(ref_no or "")):
        tok = part.strip()
        if tok and tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def _related_refund_accounts(target_account, company):
    """Return target_account plus sibling Amazon Pay/Voucher accounts for the same holder (cross-stream refunds/cashbacks)."""
    if not target_account:
        return []
    out = [target_account]
    if not company:
        return out
    low = target_account.lower()
    sibling_prefix = None
    if "amazon pay" in low:
        sibling_prefix = "Amazon Voucher"
    elif "amazon voucher" in low:
        sibling_prefix = "Amazon Pay"
    if not sibling_prefix:
        return out
    # Extract holder segment from "Amazon Pay - <Holder> - <ABBR>"
    m = re.search(r"Amazon\s+(?:Pay|Voucher)\s*-\s*(.+?)\s*-\s*[A-Za-z0-9]+$", target_account, re.I)
    holder = m.group(1).strip().lower() if m else ""
    candidates = frappe.get_all(
        "Account",
        filters={"company": company, "is_group": 0, "account_name": ["like", f"%{sibling_prefix}%"]},
        fields=["name", "account_name"],
    )
    for a in candidates:
        aname_low = (a.account_name or "").lower()
        if any(bad in aname_low for bad in ("reconciliation", "initial balance")):
            continue
        if holder and holder not in aname_low:
            continue
        if a.name not in out:
            out.append(a.name)
    return out


def _find_original_expense_by_ref(ref_no, target_account, company, amount, exclude_log=None):
    """Find an original Expense matching ref_no (including multi-order comma-separated refs & Amazon Pay/Voucher siblings) across other logs or submitted JEs."""
    ref_tokens = _split_ref_tokens(ref_no)
    clean_ref = ref_tokens[0] if ref_tokens else ""
    amt = round(abs(flt(amount or 0)), 2)
    if not ref_tokens or amt <= 0:
        return None

    rel_accounts = _related_refund_accounts(target_account, company)

    # 1. Other Email Statement Logs (Pending or Imported Expense row)
    token_clauses = []
    exact_clauses = []
    exact_params = []
    params = []
    for tok in ref_tokens:
        token_clauses.append("(r.reference_no = %s OR r.reference_no LIKE %s ESCAPE '\\\\')")
        params.extend([tok, f"%{escape_like(tok)}%"])
        exact_clauses.append("r.reference_no = %s")
        exact_params.append(tok)
    ref_where = " OR ".join(token_clauses)
    exact_where = " OR ".join(exact_clauses)
    acct_sql = ""
    order_acct_sql = ""
    if rel_accounts:
        ph = ", ".join(["%s"] * len(rel_accounts))
        acct_sql = f" AND (r.target_account IN ({ph}) OR COALESCE(r.target_account, '') = '')"
        params.extend(rel_accounts)
        order_acct_sql = "(CASE WHEN r.target_account = %s THEN 0 ELSE 1 END) ASC, "
    excl_sql = ""
    if exclude_log:
        excl_sql = " AND r.parent != %s"
        params.append(exclude_log)
    comp_sql = ""
    if company:
        comp_sql = " AND l.company = %s"
        params.append(company)

    order_params = exact_params + ([target_account] if rel_accounts else []) + [amt]
    staged = frappe.db.sql(
        f"""SELECT r.name, r.parent AS log_name, r.amount, r.reference_no, r.target_account, r.suggested_account,
                   r.family_company, r.family_tx_type, r.stage_status, r.tx_type, r.imported_reference
            FROM `tabStatement Staged Row` r
            INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
            WHERE ({ref_where})
              AND COALESCE(NULLIF(r.orig_tx_type, ''), r.tx_type) = 'Expense'
              AND (r.stage_status IN ('Pending', 'Imported') OR (r.stage_status = 'Skipped' AND r.notes LIKE '%%Contra / cancelled order%%'))
              {acct_sql}
              {excl_sql}
              {comp_sql}
            ORDER BY (CASE WHEN ({exact_where}) THEN 0 ELSE 1 END) ASC, {order_acct_sql}(CASE WHEN ABS(r.amount - %s) < 0.01 THEN 0 ELSE 1 END) ASC, r.tx_date DESC, r.creation DESC
            LIMIT 50""",
        tuple(params + order_params),
        as_dict=True,
    )
    ref_token_set = set(ref_tokens)
    staged_hit = next(
        (sr for sr in staged if ref_token_set.intersection(_split_ref_tokens(sr.reference_no))),
        None,
    )
    if staged_hit:
        sr = staged_hit
        orig_amt = round(abs(flt(sr.amount or 0)), 2)
        suggested = (sr.suggested_account or "").strip()
        fam_company = (sr.family_company or "").strip() if sr.tx_type == "Family" else ""
        fam_map = _resolve_family_mapping_for_account(company, suggested) if (company and suggested) else None
        if fam_map and not fam_company:
            fam_company = fam_map.family_company
        return {
            "source": "staged",
            "doc_name": sr.imported_reference or sr.log_name,
            "log_name": sr.log_name,
            "staged_row_name": sr.name,
            "target_account": (sr.target_account or "").strip(),
            "stage_status": sr.stage_status,
            "orig_amount": orig_amt,
            "is_full_match": abs(orig_amt - amt) < 0.01,
            "suggested_account": suggested,
            "family_company": fam_company,
            "family_tx_type": "Refund on Behalf" if fam_company else "",
        }

    # 2. Submitted Journal Entries (exact or comma-separated cheque_no)
    je_clauses = []
    je_exact_clauses = []
    je_exact_params = []
    je_params = []
    for tok in ref_tokens:
        je_clauses.append("(je.cheque_no = %s OR je.cheque_no LIKE %s ESCAPE '\\\\')")
        je_params.extend([tok, f"%{escape_like(tok)}%"])
        je_exact_clauses.append("je.cheque_no = %s")
        je_exact_params.append(tok)
    je_ref_where = " OR ".join(je_clauses)
    je_exact_where = " OR ".join(je_exact_clauses)
    je_comp_sql = ""
    if company:
        je_comp_sql = " AND je.company = %s"
        je_params.append(company)
    je_acct_sql = ""
    je_order_acct_sql = ""
    if rel_accounts:
        ph = ", ".join(["%s"] * len(rel_accounts))
        je_acct_sql = f" AND jea.account IN ({ph})"
        je_params.extend(rel_accounts)
        je_order_acct_sql = "(CASE WHEN jea.account = %s THEN 0 ELSE 1 END) ASC, "

    je_order_params = je_exact_params + ([target_account] if rel_accounts else []) + [amt]
    jes = frappe.db.sql(
        f"""SELECT je.name, je.cheque_no, jea.account AS src_account, jea.credit_in_account_currency AS cr_amt
            FROM `tabJournal Entry` je
            INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
            WHERE je.docstatus = 1
              AND ({je_ref_where})
              AND jea.credit_in_account_currency > 0
              {je_comp_sql}
              {je_acct_sql}
            ORDER BY (CASE WHEN ({je_exact_where}) THEN 0 ELSE 1 END) ASC, {je_order_acct_sql}(CASE WHEN ABS(jea.credit_in_account_currency - %s) < 0.01 THEN 0 ELSE 1 END) ASC, je.posting_date DESC, je.creation DESC
            LIMIT 50""",
        tuple(je_params + je_order_params),
        as_dict=True,
    )
    je_hit = next(
        (j for j in jes if ref_token_set.intersection(_split_ref_tokens(j.cheque_no))),
        None,
    )
    if je_hit:
        je_name = je_hit.name
        orig_amt = round(abs(flt(je_hit.cr_amt or 0)), 2)
        je_src_account = (je_hit.src_account or "").strip()
        debit_legs = frappe.db.sql(
            """SELECT account, debit_in_account_currency AS dr_amt
               FROM `tabJournal Entry Account`
               WHERE parent = %s AND debit_in_account_currency > 0
               ORDER BY debit_in_account_currency DESC""",
            (je_name,),
            as_dict=True,
        )
        counter_acc = (debit_legs[0].account or "").strip() if debit_legs else ""
        fam_company = ""
        fam_map = _resolve_family_mapping_for_account(company, counter_acc) if (company and counter_acc) else None
        if fam_map:
            fam_company = fam_map.family_company
        if not fam_company and frappe.db.exists("DocType", "Family Transaction"):
            ft_comp = frappe.db.get_value(
                "Family Transaction",
                {"primary_journal_entry": je_name, "docstatus": 1},
                "family_company",
            )
            if ft_comp:
                fam_company = ft_comp
        return {
            "source": "ledger",
            "doc_name": je_name,
            "log_name": "",
            "staged_row_name": "",
            "target_account": je_src_account,
            "stage_status": "Imported",
            "orig_amount": orig_amt,
            "is_full_match": abs(orig_amt - amt) < 0.01,
            "suggested_account": counter_acc,
            "family_company": fam_company,
            "family_tx_type": "Refund on Behalf" if fam_company else "",
        }
    return None


def _apply_deferred_contra_updates(updates):
    """Apply deferred cross-log contra skip updates after the current statement log saves."""
    for upd in (updates or []):
        other_log = frappe.get_doc("Email Statement Log", upd["log_name"])
        changed = False
        for other_row in other_log.staged_rows or []:
            if other_row.name == upd["staged_row_name"] and other_row.stage_status == "Pending":
                other_row.stage_status = "Skipped"
                other_row.notes = _merge_row_note(other_row.notes, upd["note"])
                changed = True
                break
        if changed:
            other_log.rows_skipped = sum(
                1 for r in other_log.staged_rows if r.stage_status in ("Duplicate", "Skipped")
            )
            other_log.save(ignore_permissions=True)


def _resolve_cross_log_refund(ref_no, target_account, company, amount, exclude_log=None, mark_pending_contra=True, narration="", deferred_updates=None):
    """Resolve an Income refund/cashback row against an original Expense across other logs (incl. Amazon Pay/Voucher siblings) or submitted JEs."""
    orig = _find_original_expense_by_ref(ref_no, target_account, company, amount, exclude_log=exclude_log)
    if not orig:
        return None
    clean_ref = (ref_no or "").strip()
    amt = round(abs(flt(amount or 0)), 2)
    same_account = (not orig.get("target_account")) or (orig.get("target_account") == target_account)

    if same_account and orig["source"] == "staged" and orig["stage_status"] == "Pending" and orig["is_full_match"] and mark_pending_contra:
        note = f"Contra / cancelled order (Ref: {clean_ref})"
        upd = {"log_name": orig["log_name"], "staged_row_name": orig["staged_row_name"], "note": note}
        if deferred_updates is not None:
            deferred_updates.append(upd)
        else:
            _apply_deferred_contra_updates([upd])
        return {
            "matched": True,
            "stage_status": "Skipped",
            "tx_type": "Income",
            "suggested_account": orig["suggested_account"],
            "family_company": orig["family_company"],
            "family_tx_type": orig["family_tx_type"],
            "note": note,
        }
    if orig["source"] == "staged" and orig["stage_status"] == "Skipped":
        if same_account and orig["is_full_match"] and mark_pending_contra:
            return {
                "matched": True,
                "stage_status": "Skipped",
                "tx_type": "Income",
                "suggested_account": orig["suggested_account"],
                "family_company": orig["family_company"],
                "family_tx_type": orig["family_tx_type"],
                "note": f"Contra / cancelled order (Ref: {clean_ref})",
            }
        return None

    is_cashback = bool(re.search(r"cashback|reward", (narration or ""), re.I))
    is_partial = amt < orig["orig_amount"] - 0.01
    label = "Cashback for" if is_cashback else ("Partial refund for" if is_partial else "Refund for")
    note = f"{label} {orig['doc_name']} (Ref: {clean_ref})"
    out_type = "Family" if orig["family_company"] else "Income"
    return {
        "matched": True,
        "stage_status": "Pending",
        "tx_type": out_type,
        "suggested_account": orig["suggested_account"],
        "family_company": orig["family_company"],
        "family_tx_type": orig["family_tx_type"] or ("Refund on Behalf" if orig["family_company"] else ""),
        "note": note,
    }


def _mark_contra_staged_rows(staged_rows):
    """Pair same-target, same-reference, same-amount Expense + Income rows as contra/cancelled and mark both Skipped."""
    buckets = {}
    for row in staged_rows or []:
        if row.stage_status in ("Imported", "Duplicate", "Skipped"):
            continue
        ref_no = (row.reference_no or "").strip()
        if not ref_no:
            continue
        t_type = row.orig_tx_type or row.tx_type
        if t_type not in ("Expense", "Income"):
            continue
        tgt = (row.target_account or "").strip()
        key = (tgt, ref_no, round(abs(flt(row.amount)), 2))
        buckets.setdefault(key, {"Expense": [], "Income": []})[t_type].append(row)

    for (_tgt, ref_no, _amt), sides in buckets.items():
        for exp_row, inc_row in zip(sides["Expense"], sides["Income"]):
            note = f"Contra / cancelled order (Ref: {ref_no})"
            exp_row.stage_status = "Skipped"
            exp_row.notes = _merge_row_note(exp_row.notes, note)
            inc_row.stage_status = "Skipped"
            inc_row.notes = _merge_row_note(inc_row.notes, note)


def _link_same_log_partial_refunds(staged_rows):
    """Annotate/link Pending Income rows that share any order ref token with a larger same-log Expense."""
    expenses_by_ref = {}
    for row in staged_rows or []:
        if row.stage_status in ("Duplicate", "Skipped"):
            continue
        ref_tokens = _split_ref_tokens(row.reference_no)
        if not ref_tokens:
            continue
        if (row.orig_tx_type or row.tx_type) != "Expense":
            continue
        for tok in ref_tokens:
            expenses_by_ref.setdefault(tok, []).append(row)

    for row in staged_rows or []:
        if row.stage_status != "Pending":
            continue
        if (row.orig_tx_type or row.tx_type) != "Income":
            continue
        inc_tokens = _split_ref_tokens(row.reference_no)
        if not inc_tokens:
            continue
        matched_ref = next((tok for tok in inc_tokens if tok in expenses_by_ref), "")
        if not matched_ref:
            continue
        existing_note = (row.notes or "").strip()
        if any(k in existing_note for k in ("Contra /", "Refund for ", "Partial refund for ", "Cashback for order ", "GyFTR")):
            continue
        inc_amt = round(abs(flt(row.amount)), 2)
        candidates = [
            e for e in expenses_by_ref[matched_ref]
            if round(abs(flt(e.amount)), 2) > inc_amt + 0.01
        ]
        if not candidates:
            continue
        exp_row = sorted(candidates, key=lambda e: abs(flt(e.amount) - inc_amt))[0]
        exp_amt = round(abs(flt(exp_row.amount)), 2)
        diff = round(exp_amt - inc_amt, 2)
        ref_no = matched_ref
        is_cashback = bool(re.search(r"cashback|reward", (row.narration or ""), re.I))

        if (exp_row.suggested_account or "").strip():
            # Inherit original order account for both partial refunds and order-linked cashbacks
            row.suggested_account = exp_row.suggested_account
            if (exp_row.family_company or "").strip():
                row.tx_type = "Family"
                row.family_company = exp_row.family_company
                row.family_tx_type = "Refund on Behalf"
            else:
                row.tx_type = "Income"
                row.family_company = ""

        if is_cashback:
            if (exp_row.suggested_account or "").strip():
                note = f"Cashback for order {ref_no} (Orig ₹{exp_amt:.2f})"
            else:
                note = f"Cashback for order {ref_no} (Orig ₹{exp_amt:.2f}) — map original expense first"
        elif (exp_row.suggested_account or "").strip():
            note = f"Partial refund for order {ref_no} (Orig ₹{exp_amt:.2f}, diff ₹{diff:.2f})"
        else:
            note = f"Partial refund for order {ref_no} (Orig ₹{exp_amt:.2f}, diff ₹{diff:.2f}) — map original expense first"
        if note not in existing_note:
            row.notes = _merge_row_note(existing_note, f"{existing_note} | {note}" if existing_note else note)


def _norm_assess_no(val):
    return re.sub(r"[^A-Za-z0-9]", "", str(val or "")).upper()


def _pick_utility_expense_account(company, kind):
    """Pick the best existing Expense account in `company` for 'tneb', 'water', or 'tax'."""
    if not company:
        return ""
    if kind == "tneb":
        patterns = ["%Electricity%", "%TNEB%", "%Utility Expenses%", "%Water & Utility%"]
    elif kind == "water":
        patterns = ["%Water & Utility%", "%Water%", "%Property & Municipal Tax%", "%Utility Expenses%", "%Taxes%"]
    else:
        patterns = ["%Property & Municipal Tax%", "%Municipal%", "%Taxes%", "%Tax Expense%"]
    for pat in patterns:
        acc = frappe.db.get_value(
            "Account",
            {"company": company, "is_group": 0, "root_type": "Expense", "name": ["like", pat]},
            "name",
        )
        if acc:
            return acc
    return ""


def _resolve_family_mapping_for_company(primary_company, target_company):
    if not primary_company or not target_company or primary_company == target_company:
        return None
    return get_company_mapping(primary_company, target_company)


def _resolve_property_utility_row(narration, tx_date, amount, orig_tx_type, primary_company, reference_no=""):
    """Auto-link Electricity (TNEB) and Municipal/Water Tax Expense rows to Property & right owner/payer company.

    - Electricity (TNEB): matches TNEB Meter Reading by (payment_date, amount_paid) or service_no in text;
      routes to Property.tneb_payer_company or Property.managed_by_company or Property.owner_company.
    - Municipal / Water Tax: matches normalized assessment no against Property.property_tax_assessment_no
      or water_tax_assessment_no; always routes to Property.owner_company.
    """
    if (orig_tx_type or "").strip() != "Expense":
        return None
    amt = round(abs(flt(amount or 0)), 2)
    if amt <= 0:
        return None
    narr = (narration or "").strip()
    narr_low = narr.lower()
    combined_text = f"{narr} {(reference_no or '').strip()}"

    is_tneb = any(kw in narr_low for kw in ("electricity", "tneb", "tangedco", "eb bill", "power bill"))
    is_water = any(kw in narr_low for kw in ("water bill", "water tax", "cmwssb", "chennai metropolitan water"))
    is_tax = is_water or any(kw in narr_low for kw in ("municipal tax", "property tax", "greater chennai"))
    if not is_tneb and not is_tax:
        return None

    allowed_companies = None
    if primary_company:
        from family_erp.utils.family_group import get_family_group_for_company, get_group_companies

        fg = get_family_group_for_company(primary_company)
        allowed_companies = set(get_group_companies(fg.name)) if fg else {primary_company}

    # 1. Electricity / TNEB
    if is_tneb and frappe.db.exists("DocType", "TNEB Meter Reading"):
        hit = None
        if tx_date:
            t_params = [str(getdate(tx_date)), amt]
            co_sql = ""
            if allowed_companies:
                ph = ", ".join(["%s"] * len(allowed_companies))
                co_sql = f" AND (COALESCE(owner_company, '') = '' OR owner_company IN ({ph}))"
                t_params.extend(sorted(allowed_companies))
            hits = frappe.db.sql(
                f"""SELECT name, property, owner_company, service_no, amount_paid, payment_date
                   FROM `tabTNEB Meter Reading`
                   WHERE payment_date = %s AND ABS(COALESCE(amount_paid, 0) - %s) < 0.01{co_sql}
                   LIMIT 2""",
                tuple(t_params),
                as_dict=True,
            )
            if len(hits) == 1:
                hit = hits[0]
        if not hit:
            svc_hits = re.findall(r"\b(\d{9,14})\b", combined_text)
            for sn in svc_hits:
                m_filters = {"service_no": sn}
                if allowed_companies:
                    m_filters["owner_company"] = ["in", sorted(allowed_companies)]
                m_rows = frappe.get_all(
                    "TNEB Meter Reading",
                    filters=m_filters,
                    fields=["name", "property", "owner_company", "service_no", "amount_paid", "payment_date"],
                    order_by="payment_date desc",
                    limit=1,
                )
                if m_rows:
                    hit = m_rows[0]
                    break
        if hit:
            prop_name = (hit.property or "").strip()
            prop = (
                frappe.db.get_value(
                    "Property",
                    prop_name,
                    ["name", "owner_company", "managed_by_company", "tneb_payer_company", "cost_center"],
                    as_dict=True,
                )
                if prop_name and frappe.db.exists("Property", prop_name)
                else None
            )
            owner_co = (prop.owner_company if prop else None) or hit.owner_company or primary_company
            payer_co = (
                ((prop.tneb_payer_company or prop.managed_by_company or prop.owner_company) if prop else None)
                or owner_co
                or primary_company
            )
            cc = (prop.cost_center if (prop and payer_co == prop.owner_company) else "") or ""
            label_prop = prop_name or f"Svc {hit.service_no}"
            owner_info = f"{owner_co}" if payer_co == owner_co else f"Owner: {owner_co}, EB by: {payer_co}"
            note = f"Property: {label_prop} | TNEB: {hit.service_no} ({owner_info})"
            if payer_co == primary_company:
                exp_acct = _pick_utility_expense_account(primary_company, "tneb")
                if not exp_acct:
                    return None
                return {
                    "kind": "tneb",
                    "property": prop_name,
                    "reading_name": hit.name,
                    "service_no": hit.service_no,
                    "tx_type": "Expense",
                    "suggested_account": exp_acct,
                    "family_company": "",
                    "family_tx_type": "",
                    "counterparty_account": "",
                    "cost_center": cc,
                    "note": note,
                }
            fam_map = _resolve_family_mapping_for_company(primary_company, payer_co)
            if fam_map:
                cp_acct = _pick_utility_expense_account(payer_co, "tneb") or fam_map.default_expense_account or ""
                return {
                    "kind": "tneb",
                    "property": prop_name,
                    "reading_name": hit.name,
                    "service_no": hit.service_no,
                    "tx_type": "Family",
                    "suggested_account": fam_map.primary_clearing_account,
                    "family_company": payer_co,
                    "family_tx_type": "Expense Paid on Behalf",
                    "counterparty_account": cp_acct,
                    "cost_center": cc,
                    "note": note,
                }

    # 2. Municipal / Property / Water Tax & Water Bill (always mapped to owner_company)
    if is_tax and frappe.db.exists("DocType", "Property"):
        norm_text = _norm_assess_no(combined_text)
        prop_filters = {"owner_company": ["in", sorted(allowed_companies)]} if allowed_companies else {}
        props = frappe.get_all(
            "Property",
            filters=prop_filters,
            fields=["name", "owner_company", "cost_center", "property_tax_assessment_no", "water_tax_assessment_no", "water_consumer_no"],
        )
        matched_prop = None
        matched_assess = ""
        for p in props:
            for fld in ("water_consumer_no", "water_tax_assessment_no", "property_tax_assessment_no"):
                raw_field = (p.get(fld) or "").strip()
                for part in re.split(r"[,;/]+", raw_field):
                    raw_a = part.strip()
                    norm_a = _norm_assess_no(raw_a)
                    if len(norm_a) >= 8 and norm_a in norm_text:
                        matched_prop = p
                        matched_assess = raw_a
                        break
                if matched_prop:
                    break
            if matched_prop:
                break
        if matched_prop:
            owner_co = matched_prop.owner_company or primary_company
            cc = matched_prop.cost_center or ""
            util_kind = "water" if is_water else "tax"
            lbl = "Water" if is_water else "Tax"
            note = f"Property: {matched_prop.name} | {lbl}: {matched_assess} (Owner: {owner_co})"
            if owner_co == primary_company:
                exp_acct = _pick_utility_expense_account(primary_company, util_kind)
                if not exp_acct:
                    return None
                return {
                    "kind": util_kind,
                    "property": matched_prop.name,
                    "reading_name": "",
                    "service_no": matched_assess,
                    "tx_type": "Expense",
                    "suggested_account": exp_acct,
                    "family_company": "",
                    "family_tx_type": "",
                    "counterparty_account": "",
                    "cost_center": cc,
                    "note": note,
                }
            fam_map = _resolve_family_mapping_for_company(primary_company, owner_co)
            if fam_map:
                cp_acct = _pick_utility_expense_account(owner_co, util_kind) or fam_map.default_expense_account or ""
                return {
                    "kind": util_kind,
                    "property": matched_prop.name,
                    "reading_name": "",
                    "service_no": matched_assess,
                    "tx_type": "Family",
                    "suggested_account": fam_map.primary_clearing_account,
                    "family_company": owner_co,
                    "family_tx_type": "Expense Paid on Behalf",
                    "counterparty_account": cp_acct,
                    "cost_center": cc,
                    "note": note,
                }
    return None


def _mark_tneb_reading_paid_in_map(company, reading_name, voucher_no):
    if not company or not reading_name:
        return
    key = f"family_tneb_paid_map::{company}"

    def _updater(paid_map):
        if not isinstance(paid_map, dict):
            paid_map = {}
        paid_map[reading_name] = {"paid": 1, "voucher_no": voucher_no or ""}
        return paid_map

    locked_update_default_json(key, _updater, default=dict)


def _append_property_to_narration(narration, util_match):
    """Append concise property/meter/assessment tag to narration once (idempotent)."""
    narr = (narration or "").strip()
    if not util_match:
        return narr
    prop = (util_match.get("property") or "").strip()
    svc = (util_match.get("service_no") or "").strip()
    kind_lbl = "TNEB" if util_match.get("kind") == "tneb" else ("Water" if util_match.get("kind") == "water" else "Tax")
    tag = f"[{prop} | {kind_lbl}: {svc}]" if prop and svc else (f"[{prop}]" if prop else (f"[{kind_lbl}: {svc}]" if svc else ""))
    if not tag or tag in narr:
        return narr
    return f"{narr} {tag}".strip()


_VOUCHER_DETAIL_TAG_RE = re.compile(r"\[(?:Code|PIN|Valid Till):[^\]]+\]")


def _extract_voucher_detail_tag(text):
    m = _VOUCHER_DETAIL_TAG_RE.search(text or "")
    return m.group(0).strip() if m else ""


def _append_voucher_tag_or_hint(narration, gmatch=None):
    narr = (narration or "").strip()
    vtag = (gmatch or {}).get("voucher_tag") or ""
    if vtag:
        return narr if vtag in narr else f"{narr} {vtag}".strip()
    hint = "[Check Amazon Orders for Gift Card]"
    if "Code:" not in narr and hint not in narr and re.search(r"added.*(?:gift\s*card|voucher)", narr, re.I):
        return f"{narr} {hint}".strip()
    return narr


def _resolve_gyftr_voucher_addition(ref_no, company, narration="", exclude_log=None):
    """Match an Amazon voucher/gift-card-added Income row by its 16-digit reference_no against GyFTR logs/JEs.

    Returns dict {tx_type, suggested_account, note, voucher_tag} or None.
    """
    clean_ref = (ref_no or "").strip()
    if not clean_ref or not re.match(r"^\d{10,24}$", clean_ref):
        return None
    if not re.search(r"voucher|gift\s*card|added", (narration or ""), re.I):
        return None

    import json
    cfg_raw = frappe.db.get_default(f"family_gyftr_config::{company}") or "{}"
    try:
        cfg = json.loads(cfg_raw)
    except Exception:
        cfg = {}
    voucher_acct = cfg.get("voucher_account") or frappe.db.get_value(
        "Account", {"company": company, "is_group": 0, "name": ["like", "%Gyftr%"]}, "name"
    )
    if not voucher_acct:
        return None

    params = [clean_ref]
    excl_sql = ""
    if exclude_log:
        excl_sql = " AND r.parent != %s"
        params.append(exclude_log)
    comp_sql = ""
    if company:
        comp_sql = " AND l.company = %s"
        params.append(company)
    staged_hit = frappe.db.sql(
        f"""SELECT r.parent, r.narration, r.imported_reference
            FROM `tabStatement Staged Row` r
            INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
            WHERE r.reference_no = %s
              AND (COALESCE(r.notes, '') LIKE 'GyFTR %%' OR LOWER(COALESCE(r.narration, '')) LIKE 'gyftr%%')
              {excl_sql}{comp_sql}
            LIMIT 1""",
        tuple(params),
        as_dict=True,
    )
    if staged_hit:
        src = staged_hit[0].imported_reference or staged_hit[0].parent
        return {
            "tx_type": "Transfer",
            "suggested_account": voucher_acct,
            "note": f"GyFTR match: {src} (Ref: {clean_ref})",
            "voucher_tag": _extract_voucher_detail_tag(staged_hit[0].narration),
        }

    je_hit = frappe.db.get_value(
        "Journal Entry",
        {"company": company, "docstatus": 1, "cheque_no": clean_ref},
        ["name", "user_remark"],
        as_dict=True,
    )
    if je_hit:
        return {
            "tx_type": "Transfer",
            "suggested_account": voucher_acct,
            "note": f"GyFTR ledger match: {je_hit.name} (Ref: {clean_ref})",
            "voucher_tag": _extract_voucher_detail_tag(je_hit.user_remark),
        }
    return None


def _find_possible_ledger_duplicate(company, tx_date, amount, orig_tx_type, narration="", exclude_account=""):
    """Soft cross-account check for already-imported entries (e.g. historical Firefly imports on another account).

    Matches same company + posting_date + exact amount + at least one meaningful keyword overlap in user_remark.
    Returns e.g. 'Possible duplicate in ledger: ACC-JV-2026-02530' or ''.
    """
    amt = round(abs(flt(amount or 0)), 2)
    if not company or not tx_date or amt <= 0:
        return ""
    stop = {
        "amazon", "pay", "balance", "voucher", "payment", "bill", "paid", "on", "the", "and",
        "for", "from", "with", "added", "fresh", "gift", "card", "ref", "upi", "imps", "neft",
    }
    words = [
        w.lower()
        for w in re.findall(r"[A-Za-z]{4,}", narration or "")
        if w.lower() not in stop
    ]
    if not words:
        return ""
    hits = frappe.db.sql(
        """SELECT name, user_remark
           FROM `tabJournal Entry`
           WHERE docstatus = 1
             AND company = %s
             AND posting_date = %s
             AND ABS(total_debit - %s) < 0.01
           ORDER BY creation ASC
           LIMIT 20""",
        (company, str(getdate(tx_date)), amt),
        as_dict=True,
    )
    if not hits:
        return ""
    for h in hits:
        rem_low = (h.user_remark or "").lower()
        if any(w in rem_low for w in words):
            return f"Possible duplicate in ledger: {h.name}"
    return ""


def _reparse_existing_staged_rows(log_doc):
    """Re-evaluate duplicate checks, cross-log refunds, GyFTR voucher IDs, property utilities, and rules on staged rows."""
    seen_counts = {}
    deferred_contra = []
    for row in log_doc.staged_rows or []:
        row_target = row.target_account or log_doc.target_account
        orig_tx_type = row.orig_tx_type or row.tx_type
        ref_no = (row.reference_no or "").strip()
        row_note_str = str(row.notes or "")
        is_unipay_row = row_note_str.startswith("Alert: SBI UniPay") or row_note_str.startswith("Alert: HDFC BillPay")
        hash_tx_type = (row.tx_type or "Transfer") if is_unipay_row else orig_tx_type
        item_dict = {
            "tx_date": row.tx_date,
            "tx_type": hash_tx_type,
            "amount": flt(row.amount),
            "narration": row.narration or "",
            "reference_no": ref_no,
        }
        base_rh = _compute_row_hash(row_target, item_dict, occurrence=1)
        if row.stage_status == "Imported" or "GyFTR historical registry" in row_note_str:
            seen_counts[base_rh] = seen_counts.get(base_rh, 0) + 1
            continue
        # Preserve manually Skipped rows (only re-evaluate automatically skipped rows)
        if row.stage_status == "Skipped" and not (
            "Skipped by rule" in row_note_str or "Contra / cancelled order" in row_note_str
        ):
            continue
        if is_unipay_row:
            seen_counts[base_rh] = seen_counts.get(base_rh, 0) + 1
            row.row_hash = _compute_row_hash(row_target, item_dict, occurrence=seen_counts[base_rh])
            continue
        tx_type = orig_tx_type

        # Re-run exact duplicate detection (row_hash, alert, ref_no, same-account GL)
        occ = seen_counts.get(base_rh, 0) + 1
        seen_counts[base_rh] = occ
        rh = _compute_row_hash(row_target, item_dict, occurrence=occ)
        row.row_hash = rh
        dup_why = _duplicate_reason(row_target, item_dict, rh, exclude_log=log_doc.name, occurrence=occ, company=log_doc.company)
        if dup_why:
            row.stage_status = "Duplicate"
            row.notes = _merge_row_note(row.notes, dup_why)
            continue

        # Soft cross-account hint for historical Firefly/manual entries (keeps row Pending for review)
        soft_dup = _find_possible_ledger_duplicate(
            log_doc.company, row.tx_date, row.amount, orig_tx_type, row.narration or "", exclude_account=row_target
        )

        # Start fresh so removed/tightened rules do not leave stale suggested_account values behind
        suggested = ""
        row.family_company = ""
        row.family_tx_type = "Settlement Received" if orig_tx_type == "Income" else "Expense Paid on Behalf"
        desc = (row.narration or "").strip()
        if ref_no:
            desc = f"{desc} [Ref: {ref_no}]" if desc else f"Ref: {ref_no}"

        # Prioritize exact cross-log / ledger refund match before catch-all credit rules
        if tx_type == "Income" and ref_no:
            xref = _resolve_cross_log_refund(
                ref_no, row_target, log_doc.company, row.amount, exclude_log=log_doc.name, narration=row.narration, deferred_updates=deferred_contra
            )
            if xref:
                row.stage_status = xref["stage_status"]
                row.suggested_account = ""
                if xref["suggested_account"]:
                    row.suggested_account = xref["suggested_account"]
                row.tx_type = xref["tx_type"]
                if xref["family_company"]:
                    row.family_company = xref["family_company"]
                    row.family_tx_type = xref["family_tx_type"] or "Refund on Behalf"
                row.notes = _merge_row_note(row.notes, " | ".join(x for x in (xref["note"], soft_dup) if x))
                continue

            gmatch = _resolve_gyftr_voucher_addition(
                ref_no, log_doc.company, row.narration, exclude_log=log_doc.name
            )
            if gmatch:
                row.stage_status = "Pending"
                row.tx_type = gmatch["tx_type"]
                row.suggested_account = gmatch["suggested_account"]
                row.narration = _append_voucher_tag_or_hint(row.narration, gmatch)
                row.notes = _merge_row_note(row.notes, " | ".join(x for x in (gmatch["note"], soft_dup) if x))
                continue
            elif orig_tx_type == "Income":
                row.narration = _append_voucher_tag_or_hint(row.narration, None)

        # Prioritize Property TNEB / Municipal Tax auto-linking before catch-all rules
        if tx_type == "Expense":
            util_match = _resolve_property_utility_row(
                row.narration, row.tx_date, row.amount, tx_type, log_doc.company, ref_no
            )
            if util_match:
                row.stage_status = "Pending"
                row.tx_type = util_match["tx_type"]
                row.suggested_account = util_match["suggested_account"]
                row.family_company = util_match["family_company"]
                row.family_tx_type = util_match["family_tx_type"] or "Expense Paid on Behalf"
                row.narration = _append_property_to_narration(row.narration, util_match)
                row.notes = _merge_row_note(row.notes, " | ".join(x for x in (util_match["note"], soft_dup) if x))
                continue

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
            skip_note = f"Skipped by rule: {matched_titles}" if matched_titles else "Skipped by rule"
            row.notes = _merge_row_note(row.notes, " | ".join(x for x in (skip_note, soft_dup) if x))
        else:
            row.stage_status = "Pending"
            tx_type = mut.get("transaction_type") or tx_type
            if tx_type == "Income":
                suggested = mut.get("source_account") or ""
            elif tx_type == "Transfer":
                src = mut.get("source_account") or ""
                dst = mut.get("destination_account") or ""
                suggested = (src if dst == row_target else dst) or ""
            else:
                suggested = mut.get("destination_account") or ""
            row.tx_type = tx_type
            row.suggested_account = suggested
            fam_map = _resolve_family_mapping_for_account(log_doc.company, suggested)
            if fam_map:
                row.tx_type = "Family"
                row.family_company = fam_map.family_company
                row.family_tx_type = "Settlement Received" if (row.orig_tx_type or "") == "Income" else "Expense Paid on Behalf"
            matched_titles = ", ".join(
                r.get("title") or r.get("rule_name") or ""
                for r in (rule_res.get("matched_rules") or [])
            )
            rule_note = f"Rule: {matched_titles}" if matched_titles else ""
            row.notes = _merge_row_note(row.notes, " | ".join(x for x in (rule_note, soft_dup) if x))
    _mark_contra_staged_rows(log_doc.staged_rows)
    _link_same_log_partial_refunds(log_doc.staged_rows)
    log_doc.rows_parsed = len(log_doc.staged_rows)
    log_doc.rows_skipped = sum(1 for r in log_doc.staged_rows if r.stage_status in ("Duplicate", "Skipped"))
    if not any(r.stage_status == "Imported" for r in (log_doc.staged_rows or [])):
        log_doc.status = "Parsed"
    log_doc.save(ignore_permissions=True)
    _apply_deferred_contra_updates(deferred_contra)


def parse_statement_log(log_name):
    log_doc = frappe.get_doc("Email Statement Log", log_name)
    if not log_doc.statement_rule or not log_doc.attachment_file:
        if log_doc.staged_rows:
            _reparse_existing_staged_rows(log_doc)
        return
    if any(r.stage_status == "Imported" for r in (log_doc.staged_rows or [])):
        frappe.throw(_("Cannot reparse a statement log that already has Imported rows. Re-run rules on pending rows instead."))
    rule = frappe.get_doc("Statement Email Rule", log_doc.statement_rule)
    from family_erp.tasks.holdings_sync import is_holdings_rule, sync_holdings_statement_log
    if is_holdings_rule(rule):
        sync_holdings_statement_log(log_doc, rule)
        return
    try:
        parse_meta = {}
        raw_rows = _extract_rows_from_file(log_doc.attachment_file, rule, meta=parse_meta)
        if hasattr(log_doc, "detected_accounts"):
            log_doc.detected_accounts = ", ".join(parse_meta.get("detected_suffixes") or [])
        cc_meta = parse_meta.get("cc_stmt_meta")
        if cc_meta and (cc_meta.get("due_date") or cc_meta.get("statement_date")):
            tgt_cards = {
                (item.get("target_account") or log_doc.target_account or "").strip()
                for item in raw_rows
                if (item.get("target_account") or log_doc.target_account or "").strip()
            } or ({log_doc.target_account.strip()} if log_doc.target_account else set())
            for tc in tgt_cards:
                save_cc_statement_meta(log_doc.company, tc, cc_meta, log_name=log_doc.name)
        log_doc.set("staged_rows", [])
        seen_counts = {}
        prior_debits = []
        deferred_contra = []
        for idx, item in enumerate(raw_rows, start=1):
            row_target = item.get("target_account") or log_doc.target_account
            base_rh = _compute_row_hash(row_target, item, occurrence=1)
            occ = seen_counts.get(base_rh, 0) + 1
            seen_counts[base_rh] = occ
            rh = _compute_row_hash(row_target, item, occurrence=occ)
            dup_reason = _duplicate_reason(row_target, item, rh, exclude_log=log_doc.name, occurrence=occ, company=log_doc.company)
            dup = bool(dup_reason)
            orig_tx_type = item["tx_type"]
            tx_type = orig_tx_type
            suggested = item.get("suggested_account") or rule.default_counter_account
            stage_status = "Duplicate" if dup else "Pending"
            notes = dup_reason or ""
            fam_company = ""
            fam_tx_type = ""
            xref = None
            if not dup:
                desc = (item.get("narration") or "").strip()
                ref_no = (item.get("reference_no") or "").strip()
                if ref_no:
                    desc = f"{desc} [Ref: {ref_no}]" if desc else f"Ref: {ref_no}"
                xref = None
                util_match = None
                if orig_tx_type == "Income" and ref_no:
                    xref = _resolve_cross_log_refund(
                        ref_no,
                        row_target,
                        log_doc.company,
                        item["amount"],
                        exclude_log=log_doc.name,
                        narration=item.get("narration"),
                        deferred_updates=deferred_contra,
                    )
                elif orig_tx_type == "Expense":
                    util_match = _resolve_property_utility_row(
                        item.get("narration"), item.get("tx_date"), item["amount"], orig_tx_type, log_doc.company, ref_no
                    )
                if xref:
                    stage_status = xref["stage_status"]
                    tx_type = xref["tx_type"]
                    suggested = xref["suggested_account"] or suggested
                    fam_company = xref["family_company"]
                    fam_tx_type = xref["family_tx_type"]
                    notes = _merge_row_note(notes, xref["note"])
                elif util_match:
                    stage_status = "Pending"
                    tx_type = util_match["tx_type"]
                    suggested = util_match["suggested_account"] or suggested
                    fam_company = util_match["family_company"]
                    fam_tx_type = util_match["family_tx_type"]
                    item["narration"] = _append_property_to_narration(item.get("narration"), util_match)
                    notes = _merge_row_note(notes, util_match["note"])
                else:
                    gmatch = None
                    if orig_tx_type == "Income" and ref_no:
                        gmatch = _resolve_gyftr_voucher_addition(
                            ref_no, log_doc.company, item.get("narration"), exclude_log=log_doc.name
                        )
                    if gmatch:
                        stage_status = "Pending"
                        tx_type = gmatch["tx_type"]
                        suggested = gmatch["suggested_account"] or suggested
                        item["narration"] = _append_voucher_tag_or_hint(item.get("narration"), gmatch)
                        notes = _merge_row_note(notes, gmatch["note"])
                    else:
                        if orig_tx_type == "Income":
                            item["narration"] = _append_voucher_tag_or_hint(item.get("narration"), None)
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
            fam_map = _resolve_family_mapping_for_account(log_doc.company, suggested)
            norm_narr = _normalize_refund_narration(item.get("narration"))
            cur_date = getdate(item.get("tx_date"))
            cur_amt = abs(flt(item.get("amount")))
            is_credit_side = (orig_tx_type == "Income") or (flt(item.get("amount")) < 0)
            if not xref and not fam_map and is_credit_side and norm_narr and not _is_non_refund_credit(item.get("narration"), orig_tx_type, item.get("amount")):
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
                    fam_tx_type = "Settlement Received" if (orig_dir == "Income" or orig_tx_type == "Income") else ("Refund on Behalf" if float(item.get("amount") or 0) < 0 else "Expense Paid on Behalf")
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
                "family_tx_type": fam_tx_type or ("Settlement Received" if orig_tx_type == "Income" else "Expense Paid on Behalf"),
                "stage_status": stage_status,
                "row_hash": rh,
                "notes": notes
            })
        _mark_contra_staged_rows(log_doc.staged_rows)
        _link_same_log_partial_refunds(log_doc.staged_rows)
        log_doc.rows_parsed = len(log_doc.staged_rows)
        log_doc.rows_skipped = sum(1 for r in log_doc.staged_rows if r.stage_status in ("Duplicate", "Skipped"))
        has_pending_after = any(r.stage_status == "Pending" for r in log_doc.staged_rows)
        has_error_after = any(r.stage_status == "Error" for r in log_doc.staged_rows)
        if not has_pending_after and not has_error_after:
            log_doc.status = "Imported"
        else:
            log_doc.status = "Parsed"
        log_doc.save(ignore_permissions=True)
        _apply_deferred_contra_updates(deferred_contra)
        if has_pending_after:
            if rule.auto_import:
                import_staged_rows(log_doc.name)
            elif get_auto_import_settings_for_company(log_doc.company).get("enabled"):
                run_hybrid_auto_import(log_doc.company, log_name=log_doc.name)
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
            old_note = str(row.notes or "").strip()
            sticky_parts = [p.strip() for p in old_note.split("|") if p.strip().startswith(("Alert:", "GyFTR "))]
            row.notes = " | ".join(sticky_parts)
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
            row.notes = _merge_row_note(row.notes, str(exc)[:400])[:500]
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
    elif total_imported or (not has_pending and not has_error):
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


def _cc_stmt_meta_key(company):
    return f"family_cc_stmt_meta::{company}"


def save_cc_statement_meta(company, target_account, stmt_meta, log_name=""):
    """Persist latest Credit Card PDF statement metadata (due_date, statement_date, total_amount_due)
    strictly keeping the newest statement per card account."""
    if not company or not target_account or not isinstance(stmt_meta, dict):
        return
    new_stmt_dt = (stmt_meta.get("statement_date") or "").strip()
    new_due_dt = (stmt_meta.get("due_date") or "").strip()
    if not new_stmt_dt and not new_due_dt:
        return
    new_key = new_stmt_dt or new_due_dt

    def _updater(store):
        if not isinstance(store, dict):
            store = {}
        prev = store.get(target_account) or {}
        prev_key = (prev.get("statement_date") or prev.get("due_date") or "").strip()
        if prev_key and new_key < prev_key:
            return store
        entry = {
            "statement_date": new_stmt_dt or prev.get("statement_date") or "",
            "due_date": new_due_dt or (prev.get("due_date") if new_key == prev_key else "") or "",
            "total_amount_due": stmt_meta.get("total_amount_due"),
            "log_name": log_name or prev.get("log_name") or "",
        }
        # Preserve previous due_date if same statement lacked it
        if not entry["due_date"] and new_key == prev_key and prev.get("due_date"):
            entry["due_date"] = prev["due_date"]
        store[target_account] = entry
        return store

    locked_update_default_json(_cc_stmt_meta_key(company), _updater, default={})


def _auto_import_key(company):
    return f"family_auto_import_settings::{company}"


def get_auto_import_settings_for_company(company):
    """Returns per-company Hybrid Auto-Import configuration with safe defaults."""
    import json

    defaults = {
        "enabled": False,
        "fallback_uncategorized": True,
        "uncategorized_expense": "",
        "uncategorized_income": "",
        "hold_transfers": True,
        "hold_possible_matches": True,
    }
    if not company:
        return defaults
    try:
        raw = frappe.db.get_default(_auto_import_key(company))
        data = json.loads(raw) if raw else {}
        if isinstance(data, dict):
            defaults.update({k: data[k] for k in defaults if k in data})
    except Exception:
        pass
    return defaults


def _ensure_uncategorized_account(company, root_type):
    """Find or create Uncategorized Expense / Uncategorized Income account for company."""
    target_name = "Uncategorized Income" if root_type == "Income" else "Uncategorized Expense"
    existing = frappe.db.get_value(
        "Account",
        {"company": company, "account_name": target_name, "is_group": 0, "root_type": root_type},
        "name",
    )
    if existing:
        return existing
    abbr = frappe.get_cached_value("Company", company, "abbr") or ""
    full_name = f"{target_name} - {abbr}" if abbr else target_name
    if frappe.db.exists("Account", full_name):
        return full_name
    parent_candidates = (
        ("Indirect Income", "Income") if root_type == "Income" else ("Indirect Expenses", "Expenses")
    )
    parent_acc = None
    for pname in parent_candidates:
        parent_acc = frappe.db.get_value(
            "Account",
            {"company": company, "account_name": pname, "is_group": 1, "root_type": root_type},
            "name",
        )
        if parent_acc:
            break
    if not parent_acc:
        parent_acc = frappe.db.get_value(
            "Account",
            {"company": company, "is_group": 1, "root_type": root_type},
            "name",
        )
    if not parent_acc:
        return None
    acc = frappe.get_doc({
        "doctype": "Account",
        "account_name": target_name,
        "company": company,
        "parent_account": parent_acc,
        "root_type": root_type,
        "report_type": "Profit and Loss",
        "is_group": 0,
    })
    acc.flags.ignore_permissions = True
    acc.insert()
    return acc.name


_JE_REMARK_REF_RE = re.compile(
    r"(?:UPI/(?:DR|CR)/|Cheque\s*No\.?\s*:?\s*|Ref(?:\s*No\.?|#)?\s*:?\s*)((?=[A-Z0-9]*\d)[A-Z0-9]{8,24})\b",
    re.I,
)


def _extract_je_refs(cheque_no="", user_remark=""):
    refs = set()
    cno = (cheque_no or "").strip().lower()
    if cno:
        refs.add(cno)
    for m in _JE_REMARK_REF_RE.finditer(user_remark or ""):
        refs.add(m.group(1).strip().lower())
    return refs


def _has_possible_je_match(company, tx_date, amount, reference_no="", target_account=""):
    """Check if an existing submitted JE in company matches amount (±₹0.50) within ±2 days.

    Scopes to `target_account` when provided, and treats entries as distinct when both the
    staged row and the existing JE carry non-empty references (from `cheque_no` or `user_remark`)
    with no overlap.
    """
    from frappe.utils import add_days

    if not tx_date or flt(amount) <= 0:
        return False
    d_from = str(add_days(getdate(tx_date), -2))
    d_to = str(add_days(getdate(tx_date), 2))
    amt = flt(amount)
    row_ref = (reference_no or "").strip().lower()
    acct = (target_account or "").strip()

    acct_sql = ""
    params = [company, d_from, d_to, amt]
    if acct:
        acct_sql = """AND EXISTS (
            SELECT 1 FROM `tabJournal Entry Account` jea
            WHERE jea.parent = je.name AND jea.account = %s
        )"""
        params.append(acct)

    hits = frappe.db.sql(
        f"""SELECT je.name, COALESCE(je.cheque_no, '') AS cheque_no, COALESCE(je.user_remark, '') AS user_remark
           FROM `tabJournal Entry` je
           WHERE je.company = %s AND je.docstatus = 1
             AND je.posting_date BETWEEN %s AND %s
             AND ABS(je.total_debit - %s) < 0.50
             {acct_sql}
           LIMIT 20""",
        tuple(params),
        as_dict=True,
    )
    for h in hits:
        je_refs = _extract_je_refs(h.get("cheque_no"), h.get("user_remark"))
        if row_ref and je_refs and row_ref not in je_refs:
            continue
        return True
    return False


def _resolve_je_for_ref(ref_doctype, ref_name):
    if not ref_name:
        return None
    if ref_doctype == "Journal Entry":
        return ref_name
    if ref_doctype == "Quick Expense":
        return frappe.db.get_value("Quick Expense", ref_name, "journal_entry")
    if ref_doctype == "Family Transaction":
        return frappe.db.get_value("Family Transaction", ref_name, "primary_journal_entry")
    return None


def _recompute_log_status_sql(log_name):
    counts = frappe.db.sql(
        """SELECT
             SUM(CASE WHEN stage_status = 'Imported' THEN 1 ELSE 0 END) AS imp,
             SUM(CASE WHEN stage_status IN ('Duplicate', 'Skipped') THEN 1 ELSE 0 END) AS skp,
             SUM(CASE WHEN stage_status = 'Pending' THEN 1 ELSE 0 END) AS pnd,
             SUM(CASE WHEN stage_status = 'Error' THEN 1 ELSE 0 END) AS err,
             COUNT(*) AS tot
           FROM `tabStatement Staged Row`
           WHERE parent = %s""",
        (log_name,),
        as_dict=True,
    )[0]
    imp = int(counts.imp or 0)
    skp = int(counts.skp or 0)
    pnd = int(counts.pnd or 0)
    err = int(counts.err or 0)
    if imp and (pnd or err):
        status = "Partial"
    elif imp or (not pnd and not err):
        status = "Imported"
    elif err:
        status = "Failed"
    else:
        status = "Parsed"
    frappe.db.set_value(
        "Email Statement Log",
        log_name,
        {"rows_imported": imp, "rows_skipped": skp, "status": status},
        update_modified=False,
    )
    return status


def run_hybrid_auto_import(company, log_name=None, dry_run=False, force=False):
    """
    Hybrid Auto-Import:
      - Ready rows (target + confident category, or Family tx) -> auto-import directly.
      - Missing category (when fallback_uncategorized=True) -> auto-import to Uncategorized Expense/Income
        tagged 'Needs Categorization'.
      - Holds: missing target_account, Transfer rows (when hold_transfers=True),
        and possible duplicates matching existing JEs (when hold_possible_matches=True).
    """
    from frappe.desk.doctype.tag.tag import DocTags

    cfg = get_auto_import_settings_for_company(company)
    if not force and not dry_run and not cfg.get("enabled"):
        return {"ok": True, "enabled": False, "imported_direct": 0, "imported_uncategorized": 0, "held": 0, "errors": 0, "logs_closed": 0}

    hold_transfers = bool(cfg.get("hold_transfers", True))
    hold_possible = bool(cfg.get("hold_possible_matches", True))
    use_uncat = bool(cfg.get("fallback_uncategorized", True))

    uncat_exp = cfg.get("uncategorized_expense") or ""
    uncat_inc = cfg.get("uncategorized_income") or ""
    if use_uncat and not dry_run:
        if not uncat_exp or not frappe.db.exists("Account", {"name": uncat_exp, "company": company, "is_group": 0}):
            uncat_exp = _ensure_uncategorized_account(company, "Expense") or ""
        if not uncat_inc or not frappe.db.exists("Account", {"name": uncat_inc, "company": company, "is_group": 0}):
            uncat_inc = _ensure_uncategorized_account(company, "Income") or ""

    log_cond = "AND l.name = %s" if log_name else ""
    params = [company, log_name] if log_name else [company]
    logs = frappe.db.sql(
        f"""SELECT l.name, l.target_account
            FROM `tabEmail Statement Log` l
            WHERE l.company = %s AND l.status IN ('Parsed', 'Partial')
              {log_cond}
            ORDER BY l.received_on ASC""",
        tuple(params),
        as_dict=True,
    )

    stats = {
        "ok": True,
        "enabled": bool(cfg.get("enabled")),
        "dry_run": bool(dry_run),
        "imported_direct": 0,
        "imported_uncategorized": 0,
        "held_transfer": 0,
        "held_possible_match": 0,
        "held_missing_target": 0,
        "held_needs_category": 0,
        "errors": 0,
        "error_messages": [],
        "logs_closed": 0,
        "logs_touched": 0,
    }

    for lrow in logs:
        if dry_run:
            srows = frappe.get_all(
                "Statement Staged Row",
                filters={"parent": lrow.name, "stage_status": "Pending"},
                fields=["name", "tx_date", "tx_type", "amount", "target_account", "suggested_account", "family_company", "line_no", "reference_no"],
                order_by="line_no asc",
            )
            if not srows:
                stats["logs_closed"] += 1
                continue
            held_here = 0
            for r in srows:
                tgt = (r.target_account or lrow.target_account or "").strip()
                cat = (r.suggested_account or "").strip()
                tx = (r.tx_type or "").strip()
                if not tgt:
                    stats["held_missing_target"] += 1
                    held_here += 1
                elif tx == "Transfer" and hold_transfers:
                    stats["held_transfer"] += 1
                    held_here += 1
                elif hold_possible and _has_possible_je_match(company, r.tx_date, r.amount, r.get("reference_no")):
                    stats["held_possible_match"] += 1
                    held_here += 1
                elif tx == "Family" and r.family_company:
                    stats["imported_direct"] += 1
                elif cat and "general expense" not in cat.lower():
                    stats["imported_direct"] += 1
                elif use_uncat and tx in ("Expense", "Income"):
                    stats["imported_uncategorized"] += 1
                else:
                    stats["held_needs_category"] += 1
                    held_here += 1
            if held_here == 0:
                stats["logs_closed"] += 1
            continue

        # Real execution with row lock on parent log
        frappe.db.sql("SELECT name FROM `tabEmail Statement Log` WHERE name = %s FOR UPDATE", (lrow.name,))
        log_doc = frappe.get_doc("Email Statement Log", lrow.name)
        changed_any = False
        for idx, row in enumerate(log_doc.staged_rows, start=1):
            if row.stage_status != "Pending":
                continue
            tgt = (row.target_account or log_doc.target_account or "").strip()
            cat = (row.suggested_account or "").strip()
            tx = (row.tx_type or "").strip()
            if not tgt:
                stats["held_missing_target"] += 1
                continue
            if tx == "Transfer" and hold_transfers:
                stats["held_transfer"] += 1
                continue
            if hold_possible and _has_possible_je_match(company, row.tx_date, row.amount, getattr(row, "reference_no", ""), target_account=tgt):
                stats["held_possible_match"] += 1
                continue

            is_uncat = False
            if tx == "Family" and getattr(row, "family_company", None):
                pass
            elif cat and "general expense" not in cat.lower():
                pass
            elif use_uncat and tx in ("Expense", "Income"):
                fallback_acc = uncat_inc if tx == "Income" else uncat_exp
                if not fallback_acc:
                    stats["held_needs_category"] += 1
                    continue
                row.suggested_account = fallback_acc
                is_uncat = True
            else:
                stats["held_needs_category"] += 1
                continue

            sp = f"hybrid_ai_{idx}"
            try:
                frappe.db.savepoint(sp)
                ref_doctype, ref_name = _create_ledger_entry_for_row(log_doc, row)
                if ref_doctype == "Skipped":
                    frappe.db.rollback(save_point=sp)
                    row.db_set({"stage_status": "Skipped", "notes": ref_name or "Skipped by rule"}, update_modified=False)
                    changed_any = True
                    continue
                if ref_doctype == "Unmatched":
                    frappe.db.rollback(save_point=sp)
                    stats["held_needs_category"] += 1
                    continue
                actually_uncat = False
                if is_uncat:
                    je_name = _resolve_je_for_ref(ref_doctype, ref_name)
                    if je_name:
                        je_accts = frappe.get_all(
                            "Journal Entry Account",
                            filters={"parent": je_name},
                            pluck="account",
                        )
                        actually_uncat = any(
                            "uncategorized" in (a or "").lower() or "general expense" in (a or "").lower()
                            for a in je_accts
                        )
                        if actually_uncat:
                            DocTags("Journal Entry").add(je_name, "Needs Categorization")
                    if actually_uncat:
                        row.db_set("suggested_account", row.suggested_account, update_modified=False)
                imp_note = "Auto-imported (Needs Categorization)" if actually_uncat else "Auto-imported"
                row.db_set(
                    {
                        "stage_status": "Imported",
                        "imported_reference": f"{ref_doctype}: {ref_name}",
                        "notes": _merge_row_note(row.notes, imp_note)[:500],
                    },
                    update_modified=False,
                )
                changed_any = True
                if actually_uncat:
                    stats["imported_uncategorized"] += 1
                else:
                    stats["imported_direct"] += 1
            except Exception as exc:
                frappe.db.rollback(save_point=sp)
                row.db_set({"stage_status": "Error", "notes": _merge_row_note(row.notes, str(exc)[:400])[:500]}, update_modified=False)
                stats["errors"] += 1
                if len(stats["error_messages"]) < 5:
                    stats["error_messages"].append(f"{lrow.name} row {idx}: {str(exc)[:180]}")
                changed_any = True

        # Recompute counters/status cleanly via SQL (also auto-closes 0-pending logs!)
        old_status = log_doc.status
        new_status = _recompute_log_status_sql(lrow.name)
        if changed_any or new_status != old_status:
            stats["logs_touched"] += 1
        if old_status != "Imported" and new_status == "Imported":
            stats["logs_closed"] += 1

    stats["held"] = (
        stats["held_transfer"]
        + stats["held_possible_match"]
        + stats["held_missing_target"]
        + stats["held_needs_category"]
    )
    return stats


def _strip_html(html_text):
    if not html_text:
        return ""
    import html as _html
    text = re.sub(r"<style[^>]*>.*?</style>", " ", html_text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<script[^>]*>.*?</script>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<(br|p|div|tr|li)[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</?[a-zA-Z][a-zA-Z0-9:-]*(?:\s+[^>]*)?/?>", " ", text)
    return _html.unescape(text).replace("\xa0", " ")


def retry_error_rows(log_name):
    log_doc = frappe.get_doc("Email Statement Log", log_name)
    seen_occ = {}
    for row in (log_doc.staged_rows or []):
        row_acct = getattr(row, "target_account", None) or log_doc.target_account
        row_note_str = str(getattr(row, "notes", "") or "")
        if row_note_str.startswith("Alert: SBI UniPay"):
            row_type = getattr(row, "tx_type", None) or "Transfer"
        else:
            row_type = getattr(row, "orig_tx_type", None) or row.tx_type
        item_dict = {
            "tx_date": row.tx_date,
            "tx_type": row_type,
            "amount": flt(row.amount),
            "narration": getattr(row, "narration", "") or "",
            "reference_no": row.reference_no or "",
        }
        base_rh = _compute_row_hash(row_acct, item_dict, occurrence=1)
        if row.stage_status not in ("Skipped", "Duplicate"):
            seen_occ[base_rh] = seen_occ.get(base_rh, 0) + 1
        if row.stage_status == "Error":
            row.stage_status = "Pending"
            kept = _preserve_note_prefixes(row.notes)
            row.notes = " | ".join(kept)
            occ = seen_occ.get(base_rh, 1)
            row.row_hash = _compute_row_hash(row_acct, item_dict, occurrence=occ)
            dup = _duplicate_reason(
                row_acct,
                item_dict,
                row.row_hash,
                occurrence=occ,
                exclude_log=log_name,
                company=log_doc.company,
            )
            if dup:
                row.stage_status = "Duplicate"
                row.notes = _merge_row_note(row.notes, dup)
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
                if dt.tzinfo is not None:
                    tz_name = "Asia/Kolkata"
                    try:
                        tz_name = frappe.utils.get_system_timezone() or tz_name
                    except Exception:
                        pass
                    try:
                        from zoneinfo import ZoneInfo
                        dt = dt.astimezone(ZoneInfo(tz_name))
                    except Exception:
                        try:
                            import pytz
                            dt = dt.astimezone(pytz.timezone(tz_name))
                        except Exception:
                            pass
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
    if not s or not fp or s.count("@") != 1 or any(ch.isspace() for ch in s):
        return False
    tokens = [t.strip().lower() for t in re.split(r"[,|]", str(fp)) if t.strip()]
    for tok in tokens:
        if tok.startswith("@") and "@" not in tok[1:]:
            tok = tok[1:]
        elif tok.startswith(".") and "@" not in tok:
            tok = tok[1:]
        if not tok:
            continue
        if s == tok:
            return True
        if any(ch in tok for ch in ("*", "?", "[")):
            if fnmatch.fnmatchcase(s, tok):
                if "@" not in tok:
                    # Guard against `*foo.com` matching `attacker@evilfoo.com` or `a@foo.com.evil.com`
                    dom_part = s.split("@", 1)[1]
                    if fnmatch.fnmatchcase(dom_part, tok):
                        if not tok.startswith("*"):
                            return True
                        core = tok.lstrip("*.")
                        if core and (dom_part == core or dom_part.endswith("." + core) or core.endswith("*")):
                            return True
                else:
                    return True
        elif "@" not in tok:
            if s.endswith("@" + tok) or s.endswith("." + tok):
                return True
    return False


def _match_rule(rules, msg):
    outer_sender = _extract_bare_email(msg.get("from_address"))
    forwarded_senders = _extract_forwarded_senders(msg.get("body") or "")
    if not forwarded_senders and msg.get("html_content"):
        forwarded_senders = _extract_forwarded_senders(msg.get("html_content") or "")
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
        if rule.get("filename_pattern"):
            if not attachments:
                continue
            pats = [p.strip() for p in rule["filename_pattern"].split(",") if p.strip()]
            if not any(fnmatch.fnmatchcase((a.get("filename") or "").lower(), p.lower()) for a in attachments for p in pats):
                continue
        return rule
    return None


def _pick_matching_attachments(attachments, rule):
    if not attachments:
        return []
    if not rule or not rule.get("filename_pattern"):
        stmt_exts = (".pdf", ".csv", ".xlsx", ".xls")
        out = [att for att in attachments if (att.get("filename") or "").lower().endswith(stmt_exts)]
        return out if out else [attachments[0]]
    pats = [p.strip().lower() for p in rule["filename_pattern"].split(",") if p.strip()]
    return [
        att for att in attachments
        if any(fnmatch.fnmatchcase((att.get("filename") or "").lower(), p) for p in pats)
    ]


def _pick_matching_attachment(attachments, rule):
    matches = _pick_matching_attachments(attachments, rule)
    return matches[0] if matches else None


def _resolve_target_account_for_filename(company, filename, rule):
    """Resolve target account from a masked suffix in the attachment filename using rule mappings / Account lookup."""
    fn = str(filename or "")
    m = re.search(r"[X*]{4,}(\d{4,6})(?=\D|$)", fn, flags=re.IGNORECASE)
    if m:
        suf = m.group(1)[-4:]
        resolved = _resolve_account_by_suffix(company, suf, rules=[rule] if rule else None)
        if resolved:
            return resolved
    return rule.get("target_account") if isinstance(rule, dict) else getattr(rule, "target_account", None)


def _save_private_attachment(filename, content):
    safe_name = os.path.basename(str(filename or "")).strip()
    if not safe_name:
        raise ValueError("Attachment filename is empty.")
    ext = os.path.splitext(safe_name)[1].lower()
    if ext not in ALLOWED_STATEMENT_EXTS:
        raise ValueError(f"Unsupported statement attachment type: {ext or '(none)'}")
    raw = content.encode("utf-8") if isinstance(content, str) else bytes(content or b"")
    if len(raw) > MAX_ATTACHMENT_BYTES:
        raise ValueError(f"Attachment '{safe_name}' exceeds max size of {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB.")
    return frappe.get_doc({
        "doctype": "File",
        "file_name": safe_name,
        "content": raw,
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
    return False


_PROPERTY_TAG_RE = re.compile(r"\s*\[[^\]]*\|\s*(?:TNEB|Water|Tax):\s*[^\]]+\]\s*$", re.IGNORECASE)


def _compute_row_hash(account, item, occurrence=1):
    raw_narr = _PROPERTY_TAG_RE.sub("", (item.get("narration") or "").strip()).strip().lower()
    norm_narr = " ".join(raw_narr.split())
    tx_dt = item.get("tx_date")
    tx_tp = item.get("tx_type")
    amt = flt(item.get("amount") or 0)
    ref_no = (item.get("reference_no") or "").strip().lower()
    payload = f"{account}|{tx_dt}|{tx_tp}|{amt:.2f}|{norm_narr}"
    if ref_no:
        payload = f"{payload}|ref:{ref_no}"
    elif (item.get("tx_time") or "").strip():
        payload = f"{payload}|time:{item.get('tx_time').strip()}"
    if occurrence and occurrence > 1:
        payload = f"{payload}|#{occurrence}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _staged_duplicate_reason(row_hash, exclude_log=None, company=None):
    if company:
        params = [row_hash, company]
        excl_sql = ""
        if exclude_log:
            excl_sql = " AND r.parent != %s"
            params.append(exclude_log)
        existing = frappe.db.sql(
            f"""SELECT r.name FROM `tabStatement Staged Row` r
                INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
                WHERE r.row_hash = %s
                  AND r.stage_status IN ('Pending', 'Imported')
                  AND l.company = %s{excl_sql}
                LIMIT 1""",
            tuple(params),
            as_dict=True,
        )
        return "Duplicate row" if existing else ""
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


def _alert_duplicate_reason(account, item, exclude_log=None, company=None, occurrence=1):
    """If an incoming statement row was already captured by an instant Email Alert, return duplicate reason."""
    ref_no = (item.get("reference_no") or "").strip()
    tx_dt = item.get("tx_date")
    tx_tp = item.get("tx_type")
    amt = round(flt(item.get("amount") or 0), 2)
    eff_company = company or (frappe.db.get_value("Account", account, "company") if account else None)
    if ref_no:
        params = [ref_no]
        tp_sql = ""
        if tx_tp:
            tp_sql = " AND COALESCE(NULLIF(r.orig_tx_type, ''), r.tx_type) = %s"
            params.append(tx_tp)
        excl_sql = ""
        if exclude_log:
            excl_sql = " AND r.parent != %s"
            params.append(exclude_log)
        acct_sql = ""
        if account:
            acct_sql = " AND (r.target_account = %s OR COALESCE(r.target_account, '') = '')"
            params.append(account)
        comp_sql = ""
        if eff_company:
            comp_sql = " AND l.company = %s"
            params.append(eff_company)
        hits = frappe.db.sql(
            f"""SELECT r.parent, r.stage_status
                FROM `tabStatement Staged Row` r
                INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
                WHERE r.reference_no = %s{tp_sql} AND r.stage_status IN ('Pending', 'Imported')
                  AND COALESCE(r.notes, '') LIKE 'Alert:%%'{excl_sql}{acct_sql}{comp_sql}
                ORDER BY r.creation DESC""",
            tuple(params),
            as_dict=True,
        )
        if len(hits) >= (occurrence or 1):
            return f"Already captured by email alert ({hits[0].parent}, Ref {ref_no})"
    if tx_dt and amt > 0:
        # For incoming alert emails, never use the ±2-day fuzzy match against other alerts:
        # repeat card purchases of the same amount (e.g. multiple GyFTR vouchers) are distinct
        # transactions. When a card timestamp is present, match only the exact date + time.
        if item.get("source_kind") == "alert":
            tx_time = (item.get("tx_time") or "").strip()
            if not tx_time:
                return ""
            params = [tx_dt, tx_tp or "Expense", amt, f"%[Time: {tx_time}]%"]
            excl_sql = ""
            if exclude_log:
                excl_sql = " AND r.parent != %s"
                params.append(exclude_log)
            acct_sql = ""
            if account:
                acct_sql = " AND (r.target_account = %s OR COALESCE(r.target_account, '') = '')"
                params.append(account)
            comp_sql = ""
            if eff_company:
                comp_sql = " AND l.company = %s"
                params.append(eff_company)
            hits = frappe.db.sql(
                f"""SELECT r.parent
                    FROM `tabStatement Staged Row` r
                    INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
                    WHERE r.tx_date = %s AND COALESCE(NULLIF(r.orig_tx_type, ''), r.tx_type) = %s
                      AND ABS(r.amount - %s) < 0.01
                      AND r.stage_status IN ('Pending', 'Imported')
                      AND COALESCE(r.notes, '') LIKE 'Alert:%%'
                      AND COALESCE(r.notes, '') LIKE %s{excl_sql}{acct_sql}{comp_sql}
                    ORDER BY r.creation DESC""",
                tuple(params),
                as_dict=True,
            )
            if len(hits) >= (occurrence or 1):
                return f"Already captured by email alert ({hits[0].parent}, Time {tx_time})"
            return ""
        from frappe.utils import add_days, getdate
        d_lo = str(add_days(getdate(tx_dt), -2))
        d_hi = str(add_days(getdate(tx_dt), 2))
        params = [d_lo, d_hi, tx_tp or "Expense", amt]
        excl_sql = ""
        if exclude_log:
            excl_sql = " AND r.parent != %s"
            params.append(exclude_log)
        acct_sql = ""
        if account:
            acct_sql = " AND (r.target_account = %s OR COALESCE(r.target_account, '') = '')"
            params.append(account)
        comp_sql = ""
        if eff_company:
            comp_sql = " AND l.company = %s"
            params.append(eff_company)
        ref_compat_sql = ""
        if ref_no:
            ref_compat_sql = " AND (COALESCE(r.reference_no, '') = '' OR r.reference_no = %s)"
            params.append(ref_no)
        hits = frappe.db.sql(
            f"""SELECT r.parent
                FROM `tabStatement Staged Row` r
                INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
                WHERE r.tx_date BETWEEN %s AND %s AND COALESCE(NULLIF(r.orig_tx_type, ''), r.tx_type) = %s
                  AND ABS(r.amount - %s) < 0.01
                  AND r.stage_status IN ('Pending', 'Imported')
                  AND COALESCE(r.notes, '') LIKE 'Alert:%%'{excl_sql}{acct_sql}{comp_sql}{ref_compat_sql}
                ORDER BY r.creation DESC""",
            tuple(params),
            as_dict=True,
        )
        if len(hits) >= (occurrence or 1):
            return f"Already captured by email alert ({hits[0].parent})"
    return ""


def _duplicate_reason(account, item, row_hash, exclude_log=None, occurrence=1, company=None):
    staged_dup = _staged_duplicate_reason(row_hash, exclude_log=exclude_log, company=company)
    if staged_dup:
        return staged_dup
    alert_dup = _alert_duplicate_reason(account, item, exclude_log=exclude_log, company=company, occurrence=occurrence)
    if alert_dup:
        return alert_dup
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
    # Distinct timestamped alert emails without a reference number (e.g. multiple same-day
    # GyFTR SmartBuy card charges) are already deduplicated by (date, tx_time, amount, account)
    # above; do not suppress them via the date+amount GL count check.
    if item.get("source_kind") == "alert" and (item.get("tx_time") or "").strip() and not (item.get("reference_no") or "").strip():
        return ""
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
        s = s[1:-1].strip()
    s = re.sub(r"(?:₹|\bRs\.?|\bINR\b)", "", s, flags=re.IGNORECASE).strip()
    s_low = s.lower()
    if re.search(r"(?<![a-z])dr\b", s_low) and not re.search(r"(?<![a-z])cr\b", s_low):
        neg = True
    if s.endswith("-"):
        neg = True
        s = s[:-1].strip()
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
        has_date = any(re.search(r"\bdate\b", c) for c in lows)
        has_amt = any(re.search(r"\b(?:debit|withdrawal|withdrawals|credit|deposit|deposits|amount|dr|cr)\b", c) for c in lows)
        if has_date and has_amt:
            header_idx = i
            for idx, h in enumerate(lows):
                has_dr_token = bool(re.search(r"\b(?:debit|withdrawal|withdrawals|dr)\b", h))
                has_cr_token = bool(re.search(r"\b(?:credit|deposit|deposits|cr)\b", h))
                has_amt_token = bool(re.search(r"\b(?:amount|amt)\b", h))
                if re.search(r"\bval(?:ue)?\b", h) and re.search(r"\bdate\b", h) and "val_date" not in col_map:
                    col_map["val_date"] = idx
                elif re.search(r"\bdate\b", h) and "date" not in col_map:
                    col_map["date"] = idx
                elif re.search(r"\b(?:narr|narration|particular|particulars|desc|description|merchant|remark|remarks|detail|details)\b", h) and "narration" not in col_map:
                    col_map["narration"] = idx
                elif re.search(r"\b(?:ref|reference|utr|chq|cheque|auth)\b", h) and "ref" not in col_map:
                    col_map["ref"] = idx
                elif re.search(r"\b(?:bal|balance)\b", h) and "bal" not in col_map:
                    col_map["bal"] = idx
                elif has_dr_token and has_cr_token and not has_amt_token and "drcr" not in col_map:
                    col_map["drcr"] = idx
                elif has_dr_token and not has_cr_token and "debit" not in col_map:
                    col_map["debit"] = idx
                elif has_cr_token and not has_dr_token and "credit" not in col_map:
                    col_map["credit"] = idx
                elif (has_amt_token or (has_dr_token and has_cr_token)) and "amt" not in col_map:
                    col_map["amt"] = idx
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
        drcr_raw = cells[col_map["drcr"]] if "drcr" in col_map and col_map["drcr"] < len(cells) else ""
        if "debit" in col_map and col_map["debit"] < len(cells):
            raw_d_txt = cells[col_map["debit"]]
            d_val = _parse_amount_val(raw_d_txt)
            if abs(d_val) > 0:
                if re.search(r"(?<![a-z])cr\b", raw_d_txt, re.IGNORECASE):
                    tx_type = credit_type
                else:
                    tx_type = debit_type
                amt = abs(d_val)
        if tx_type is None and "credit" in col_map and col_map["credit"] < len(cells):
            raw_c_txt = cells[col_map["credit"]]
            c_val = _parse_amount_val(raw_c_txt)
            if abs(c_val) > 0:
                if re.search(r"(?<![a-z])dr\b", raw_c_txt, re.IGNORECASE) or (c_val < 0 and not re.search(r"(?<![a-z])cr\b", raw_c_txt, re.IGNORECASE)):
                    tx_type = debit_type
                else:
                    tx_type = credit_type
                amt = abs(c_val)
        if tx_type is None and "amt" in col_map and col_map["amt"] < len(cells):
            raw_a_txt = cells[col_map["amt"]]
            raw_a = _parse_amount_val(raw_a_txt)
            if abs(raw_a) > 0:
                hint_txt = f"{raw_a_txt} {drcr_raw}"
                if re.search(r"(?<![a-z])cr\b", hint_txt, re.IGNORECASE):
                    tx_type = credit_type
                elif re.search(r"(?<![a-z])dr\b", hint_txt, re.IGNORECASE):
                    tx_type = debit_type
                else:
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
        m_masked = re.search(r"[X*]{4,}(\d{4,6})\b", suffix, flags=re.IGNORECASE)
        if m_masked:
            suffix = m_masked.group(1).upper()
        else:
            suffix = re.sub(r"[^0-9A-Za-z]", "", suffix).upper()
        parts = [p.strip() for p in rhs.split("|")]
        target = parts[0] if len(parts) > 0 else ""
        counter = parts[1] if len(parts) > 1 else ""
        sfilter = parts[2] if len(parts) > 2 else ""
        is_skip = target.upper() == "SKIP" or sfilter.lower() == "skip"
        if suffix and (target or is_skip):
            mappings[suffix] = {
                "target_account": "" if is_skip else target,
                "default_counter_account": "" if is_skip else counter,
                "section_filter": "Skip" if is_skip else (sfilter or "Auto"),
                "skip": is_skip,
            }
    return mappings


def _detect_page_account_suffix(page_text, known_suffixes=None):
    if not page_text:
        return None
    upper = page_text.upper()
    search_text = page_text[upper.find("TRANSACTION DETAILS"):] if "TRANSACTION DETAILS" in upper else page_text
    matches = [m.upper() for m in re.findall(r"[X*]{4,}(\d{4,6})", search_text, flags=re.IGNORECASE)]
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
    max_rows = 50000
    if low_fn.endswith(".xls"):
        import datetime as _dt
        import xlrd
        book = xlrd.open_workbook(file_contents=raw_bytes)
        sheet = book.sheet_by_index(0)
        nrows = min(sheet.nrows, max_rows)
        matrix = []
        for r in range(nrows):
            row_vals = []
            for c in range(sheet.ncols):
                cell = sheet.cell(r, c)
                if cell.ctype == xlrd.XL_CELL_DATE:
                    try:
                        y, mo, d, *_ = xlrd.xldate_as_tuple(cell.value, book.datemode)
                        row_vals.append(_dt.date(y, mo, d).isoformat())
                        continue
                    except Exception:
                        pass
                row_vals.append(cell.value)
            matrix.append(row_vals)
        return _normalize_table_rows(matrix, rule)
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=True)
    try:
        ws = wb.active
        matrix = []
        for i, r in enumerate(ws.iter_rows(values_only=True)):
            if i >= max_rows:
                break
            matrix.append(list(r))
    finally:
        wb.close()
    return _normalize_table_rows(matrix, rule)


def _is_hdfc_cc_statement(pages_text, pkey="auto"):
    if (pkey or "").lower() == "hdfc_cc_pdf":
        return True
    if (pkey or "auto").lower() != "auto":
        return False
    joined = "\n".join(pages_text or []).upper()
    if "HDFC BANK CREDIT CARDS" in joined or "CREDIT CARD STATEMENT" in joined:
        return True
    return any(re.search(r"\d{2}/\d{2}/\d{4}\|\s*\d{2}:\d{2}\s+.+?\s+C\s*[0-9,]", t or "") for t in (pages_text or []))


def _clean_hdfc_body(body):
    text = re.sub(r"\s+", " ", (body or "").strip())
    # Strip trailing rewards delta like '+ 50' or '- 5' when present right before amount
    text = re.sub(r"\s+[+-]\s+\d+(?:\.\d+)?\s*$", "", text)
    return text.strip()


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


def _is_dbs_cc_statement(pages_text, pkey="auto"):
    if pkey == "dbs_cc":
        return True
    if pkey != "auto":
        return False
    joined = "\n".join((pages_text or [])[:2]).upper()
    has_dbs = (
        "DBS SPARK" in joined
        or "DBS BANK INDIA" in joined
        or "27AAGCD5838A2ZS" in joined
    )
    return has_dbs and (
        "DOMESTIC TRANSACTIONS" in joined
        and "AMOUNT IN INR" in joined
    )


def _is_sc_cc_statement(pages_text, pkey="auto"):
    if pkey == "sc_cc":
        return True
    if pkey != "auto":
        return False
    joined = "\n".join((pages_text or [])[:2]).upper()
    has_sc = (
        "STANDARD CHARTERED" in joined
        or "27AABCS4681D2ZD" in joined
        or "WWW.SC.COM/IN" in joined
        or "WWW.SC.BANK.IN" in joined
    )
    return has_sc and (
        "CREDIT CARD STATEMENT" in joined
        and "DATE DESCRIPTION" in joined
        and "AMOUNT (INR)" in joined
    )


def _is_axis_cc_statement(pages_text, pkey="auto"):
    if pkey == "axis_cc":
        return True
    if pkey != "auto":
        return False
    joined = "\n".join((pages_text or [])[:2]).upper()
    has_axis = (
        "AXIS BANK" in joined
        or "AXIS.BANK.IN" in joined
        or "27AAACU2414K3ZD" in joined
    )
    return has_axis and (
        "ACCOUNT SUMMARY" in joined
        and "TRANSACTION DETAILS" in joined
        and "MERCHANT CATEGORY" in joined
        and "AMOUNT (RS.)" in joined
    )


def _is_kotak_cc_statement(pages_text, pkey="auto"):
    if pkey == "kotak_cc":
        return True
    if pkey != "auto":
        return False
    joined = "\n".join((pages_text or [])[:2]).upper()
    has_kotak_issuer = (
        "KOTAK MAHINDRA BANK" in joined
        or "27AAACK4409J3ZI" in joined
        or "KOTAK.COM" in joined
        or "KOTAK.BANK.IN" in joined
    )
    if has_kotak_issuer:
        return (
            "TRANSACTIONS DETAILS" in joined
            or "MONTHLY STATEMENT FOR YOUR" in joined
            or "CREDIT CARD" in joined
        )
    return "KOTAK" in joined and (
        "TRANSACTIONS DETAILS" in joined
        or "MONTHLY STATEMENT FOR YOUR" in joined
    )


def _is_hdfc_bank_statement(pages_text, pkey="auto"):
    if pkey == "hdfc_bank":
        return True
    if pkey != "auto":
        return False
    joined = "\n".join((pages_text or [])[:2]).upper()
    compact = re.sub(r"\s+", "", joined)
    is_combined = (
        ("HDFC" in joined or "SAVINGS ACCOUNT DETAILS" in joined)
        and "TXN DATE" in joined
        and "WITHDRAWALS" in joined
        and "DEPOSITS" in joined
        and "CLOSING BALANCE" in joined
    )
    is_netbanking = (
        "HDFC" in compact
        and "NARRATION" in compact
        and "VALUEDT" in compact
        and "CLOSINGBALANCE" in compact
        and ("WITHDRAWALAMT" in compact or "DEPOSITAMT" in compact)
    )
    return is_combined or is_netbanking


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


_YONO_SBI_TX_LINE_RE = re.compile(
    r"^(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\s+(.+?)\s+(-|[0-9,]+\.\d{2})\s+(-|[0-9,]+\.\d{2})\s+([0-9,]+\.\d{2})$"
)
_YONO_SBI_ACCT_RE = re.compile(r"Account\s+Number\s*:\s*(\d{6,})", re.IGNORECASE)
_YONO_SBI_PREFIX_RE = re.compile(
    r"^(DEP\s+TFR|WDL\s+TFR|POS\s+ATM\s+PURCH(?:\s+OTHPG)?|CEMTEX\s+DEP(?:\s+RREF)?|ACH|NEFT|RTGS|IMPS|INB|CHG|INT)\b",
    re.IGNORECASE,
)


def _is_yono_sbi_statement(pages_text, pkey="auto"):
    if pkey == "yono_sbi":
        return True
    if pkey != "auto":
        return False
    first = (pages_text[0] if pages_text else "") or ""
    up = first.upper()
    if "STATE BANK OF INDIA" not in up or "STATEMENT OF ACCOUNT" not in up:
        return False
    return any(_YONO_SBI_TX_LINE_RE.match(ln.strip()) for ln in first.splitlines())


def _extract_yono_sbi_rows(pages_text, rule, mappings, meta=None):
    all_text = "\n".join(pages_text or [])
    m_acct = _YONO_SBI_ACCT_RE.search(all_text)
    suffix = m_acct.group(1)[-4:] if m_acct else None
    if meta is not None and suffix:
        meta["detected_suffixes"] = [suffix]
    override = mappings.get(suffix) if (mappings and suffix) else None
    if override and override.get("skip"):
        return []
    eff_rule = _SectionRuleProxy(rule, override) if override else rule
    target_account = getattr(eff_rule, "target_account", None) or getattr(rule, "target_account", None)
    debit_tx_type = getattr(eff_rule, "debit_tx_type", None) or "Expense"
    credit_tx_type = getattr(eff_rule, "credit_tx_type", None) or "Income"

    rows = []
    cur = None
    pending_prefix = ""
    in_summary = False

    def _flush():
        nonlocal cur
        if not cur:
            return
        narr = re.sub(r"\s+", " ", " ".join(p for p in cur["parts"] if p)).strip()
        # Strip trailing standalone '-' ref placeholder
        narr = re.sub(r"\s+-\s*$", "", narr).strip()
        ref_no = ""
        m_ref = re.search(
            r"\b(?:UPI/(?:CR|DR)/|OTHPG\s+|SBIY\d*|REF\s*NO\.?\s*[:#]?\s*|UTR\s*[:#]?\s*)(\d{12,})\b|\b(AXN[A-Z0-9]+|CNRBH\d+)\b",
            narr,
            re.IGNORECASE,
        )
        if m_ref:
            ref_no = m_ref.group(1) or m_ref.group(2)
        rows.append({
            "tx_date": cur["tx_date"],
            "value_date": cur["value_date"],
            "tx_type": cur["tx_type"],
            "amount": cur["amount"],
            "narration": narr,
            "reference_no": ref_no,
            "balance_after": cur["balance_after"],
            "target_account": target_account,
        })
        cur = None

    for txt in (pages_text or []):
        for raw_ln in (txt or "").splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            up = ln.upper()
            if up.startswith("STATEMENT SUMMARY") or up.startswith("PLEASE DO NOT SHARE"):
                _flush()
                in_summary = True
                continue
            if in_summary:
                continue
            if up == "BALANCE" or up.startswith("PAGE NO."):
                continue
            m = _YONO_SBI_TX_LINE_RE.match(ln)
            if m:
                _flush()
                tx_d, val_d, desc_part, dr_s, cr_s, bal_s = m.groups()
                tx_date = datetime.datetime.strptime(tx_d, "%d/%m/%Y").strftime("%Y-%m-%d")
                value_date = datetime.datetime.strptime(val_d, "%d/%m/%Y").strftime("%Y-%m-%d")
                dr_amt = flt(dr_s.replace(",", "")) if dr_s != "-" else 0.0
                cr_amt = flt(cr_s.replace(",", "")) if cr_s != "-" else 0.0
                if dr_amt > 0:
                    tx_type, amount = debit_tx_type, dr_amt
                elif cr_amt > 0:
                    tx_type, amount = credit_tx_type, cr_amt
                else:
                    pending_prefix = ""
                    continue
                parts = []
                if pending_prefix:
                    parts.append(pending_prefix)
                    pending_prefix = ""
                desc_clean = re.sub(r"\s+-\s*$", "", desc_part).strip()
                if desc_clean:
                    parts.append(desc_clean)
                cur = {
                    "tx_date": tx_date,
                    "value_date": value_date,
                    "tx_type": tx_type,
                    "amount": amount,
                    "balance_after": flt(bal_s.replace(",", "")),
                    "parts": parts,
                }
                continue
            if _YONO_SBI_PREFIX_RE.match(ln) and len(ln) <= 30:
                pending_prefix = ln
                continue
            if cur is not None:
                cur["parts"].append(ln)
    _flush()
    return rows


def _extract_pdf_rows(raw_bytes, rule, meta=None):
    import pdfplumber
    from pypdf import PdfReader

    if len(raw_bytes or b"") > MAX_ATTACHMENT_BYTES:
        raise ValueError(f"PDF exceeds maximum allowed size ({MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB).")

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
    is_enc = bool(reader.is_encrypted)
    open_pwd = None
    if is_enc:
        if not pwd:
            raise ValueError("PDF is password protected; set the PDF Password on the rule.")
        if not reader.decrypt(pwd):
            raise ValueError("Incorrect PDF password.")
        open_pwd = pwd
    if len(reader.pages) > MAX_PDF_PAGES:
        raise ValueError(f"PDF exceeds maximum allowed page count ({MAX_PDF_PAGES} pages).")
    pdf_stream.seek(0)

    mappings = _parse_account_mappings(rule)
    pkey = (getattr(rule, "parser_key", "auto") or "auto").lower()
    current_suffix = None
    detected_suffixes = []
    extracted = []

    def _open_pdfplumber():
        if open_pwd:
            try:
                return pdfplumber.open(pdf_stream, password=open_pwd)
            except Exception:
                from pypdf import PdfWriter
                pdf_stream.seek(0)
                dec_reader = PdfReader(pdf_stream)
                dec_reader.decrypt(open_pwd)
                writer = io.BytesIO()
                pw = PdfWriter()
                for pg in dec_reader.pages:
                    pw.add_page(pg)
                pw.write(writer)
                return pdfplumber.open(io.BytesIO(writer.getvalue()))
        return pdfplumber.open(pdf_stream)

    with _open_pdfplumber() as pdf:
        pages_text = [page.extract_text() or "" for page in pdf.pages]

        def _capture_cc_meta():
            if isinstance(meta, dict):
                try:
                    from family_erp.tasks.parsers.indian_banks import extract_cc_statement_meta
                    cm = extract_cc_statement_meta(pages_text)
                    if cm:
                        meta["cc_stmt_meta"] = cm
                except Exception as exc:
                    frappe.logger("family_erp").warning(f"Failed to extract CC statement metadata: {exc}")

        # 1. Custom inline JSON parser config override on the Statement Email Rule
        inline_cfg_raw = (getattr(rule, "parser_config_json", None) or "").strip()
        if inline_cfg_raw:
            import json as _json
            from family_erp.tasks.parsers.engine import extract_rows_with_config, validate_parser_config

            ok_cfg, cfg_errs = validate_parser_config(inline_cfg_raw, allow_post_hook=False)
            if not ok_cfg:
                raise ValueError(f"Invalid custom parser_config_json on rule: {'; '.join(cfg_errs)}")
            _capture_cc_meta()
            return extract_rows_with_config(pages_text, rule, mappings, _json.loads(inline_cfg_raw), meta=meta, allow_post_hook=False)

        # 2. Custom Statement Parser Template (tenant-private or global DB override)
        if pkey and pkey != "auto":
            from family_erp.tasks.parsers.engine import _load_db_template_config, extract_rows_with_config

            rule_fg = getattr(rule, "family_group", None)
            if not rule_fg and getattr(rule, "company", None):
                _fg_obj = get_group_settings_for_company(rule.company)
                rule_fg = _fg_obj.name if _fg_obj and _fg_obj.doctype == "Family Group" else None
            db_tpl_cfg = _load_db_template_config(pkey, family_group=rule_fg)
            if isinstance(db_tpl_cfg, dict):
                _capture_cc_meta()
                return extract_rows_with_config(pages_text, rule, mappings, db_tpl_cfg, meta=meta, allow_post_hook=False)
            if pkey == "custom_json":
                raise ValueError("Rule uses parser_key='custom_json' but neither parser_config_json nor a matching Statement Parser Template is configured.")

        if _is_hdfc_bank_statement(pages_text, pkey=pkey):
            return _extract_hdfc_bank_rows(pages_text, rule, mappings, meta=meta)
        if _is_canara_bank_statement(pages_text, pkey=pkey):
            return _extract_canara_bank_rows(pages_text, rule, mappings, meta=meta)
        if _is_sbi_cc_statement(pages_text, pkey=pkey):
            _capture_cc_meta()
            return _extract_sbi_cc_rows(pages_text, rule, mappings, meta=meta)
        if _is_au_cc_statement(pages_text, pkey=pkey):
            _capture_cc_meta()
            return _extract_au_cc_rows(pages_text, rule, mappings, meta=meta)
        if _is_axis_cc_statement(pages_text, pkey=pkey):
            _capture_cc_meta()
            return _extract_axis_cc_rows(pages_text, rule, mappings, meta=meta)
        if _is_sc_cc_statement(pages_text, pkey=pkey):
            _capture_cc_meta()
            return _extract_sc_cc_rows(pages_text, rule, mappings, meta=meta)
        if _is_dbs_cc_statement(pages_text, pkey=pkey):
            _capture_cc_meta()
            return _extract_dbs_cc_rows(pages_text, rule, mappings, meta=meta)
        if _is_hdfc_cc_statement(pages_text, pkey=pkey):
            _capture_cc_meta()
            return _extract_hdfc_cc_rows(pages_text, rule, mappings, meta=meta)
        if _is_kotak_cc_statement(pages_text, pkey=pkey):
            _capture_cc_meta()
            return _extract_kotak_cc_rows(pages_text, rule, mappings, meta=meta)
        if _is_yono_sbi_statement(pages_text, pkey=pkey):
            return _extract_yono_sbi_rows(pages_text, rule, mappings, meta=meta)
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
            if override and override.get("skip"):
                continue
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
                    except Exception as exc:
                        frappe.logger("family_erp").warning(f"OCR fallback failed for statement page: {exc}")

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
        settings = get_group_settings_for_company(company)
    except Exception:
        return None
    if not settings or company != settings.primary_company:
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


_REMARK_REF_RE = re.compile(r"\[Ref:\s*([^\]]+)\]", re.I)


def backfill_je_reference_numbers(dry_run=True, company=None):
    """Extract [Ref: ...] from submitted Journal Entry.user_remark into cheque_no/cheque_date when empty."""
    params = []
    comp_sql = ""
    if company:
        comp_sql = " AND company = %s"
        params.append(company)
    rows = frappe.db.sql(
        f"""SELECT name, posting_date, user_remark
            FROM `tabJournal Entry`
            WHERE docstatus = 1
              AND COALESCE(cheque_no, '') = ''
              AND user_remark LIKE '%%[Ref:%%'
              {comp_sql}
            ORDER BY posting_date ASC""",
        tuple(params),
        as_dict=True,
    )
    candidates = []
    for r in rows:
        m = _REMARK_REF_RE.search(r.user_remark or "")
        if not m:
            continue
        ref_val = m.group(1).strip()[:140]
        if not ref_val:
            continue
        candidates.append({"name": r.name, "posting_date": str(r.posting_date), "cheque_no": ref_val})
    if not dry_run:
        for c in candidates:
            _set_je_reference(c["name"], c["cheque_no"], c["posting_date"])
        frappe.db.commit()
    return {
        "dry_run": bool(dry_run),
        "scanned": len(rows),
        "matched": len(candidates),
        "updated": 0 if dry_run else len(candidates),
        "sample": candidates[:10],
    }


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
    row_notes_str = str(getattr(row, "notes", None) or "")
    is_linked_refund = (
        (orig_tx_type == "Income" or tx_type == "Income")
        and bool(ref_no)
        and (
            "Refund for " in row_notes_str
            or "Partial refund for " in row_notes_str
            or "Cashback for " in row_notes_str
        )
    )
    if not is_linked_refund and (orig_tx_type == "Income" or tx_type == "Income") and ref_no:
        xref_import = _resolve_cross_log_refund(
            ref_no,
            target_account,
            company,
            amt,
            exclude_log=log_doc.name,
            mark_pending_contra=False,
        )
        if xref_import and xref_import.get("suggested_account"):
            is_linked_refund = True
            if not counter_acc:
                counter_acc = xref_import["suggested_account"]
            if xref_import.get("family_company"):
                tx_type = "Family"
                if not getattr(row, "family_company", None):
                    row.family_company = xref_import["family_company"]
                if not getattr(row, "family_tx_type", None):
                    row.family_tx_type = xref_import.get("family_tx_type") or "Refund on Behalf"

    mut = {}
    util_match_import = None
    # Do not overwrite explicit manual user edits to suggested_account/tx_type on Pending rows
    has_manual_override = bool(counter_acc) and (
        ("Rule:" not in row_notes_str) or bool(getattr(row, "is_manual_override", 0))
    )
    if not is_linked_refund and not has_manual_override and (orig_tx_type or tx_type) == "Expense":
        util_match_import = _resolve_property_utility_row(
            row.narration, row.tx_date, amt, "Expense", company, ref_no
        )
        if util_match_import:
            tx_type = util_match_import["tx_type"]
            counter_acc = util_match_import["suggested_account"] or counter_acc
            if util_match_import["family_company"]:
                row.family_company = util_match_import["family_company"]
                row.family_tx_type = util_match_import["family_tx_type"] or "Expense Paid on Behalf"
            if util_match_import["property"] and f"[{util_match_import['property']}]" not in desc:
                desc = f"{desc} [{util_match_import['property']}]"

    if not is_linked_refund and not util_match_import and not has_manual_override:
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
        is_inflow_transfer = (tx_type == "Transfer" and orig_tx_type == "Income")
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
    fam_company = (getattr(row, "family_company", None) or "").strip() if (tx_type == "Family" or fam_map) else ""
    fam_tx_type = (getattr(row, "family_tx_type", None) or "").strip()
    if fam_map:
        if not fam_company:
            fam_company = fam_map.family_company
        if not fam_tx_type:
            fam_tx_type = "Settlement Received" if tx_type == "Income" else ("Refund on Behalf" if float(getattr(row, "amount", 0) or 0) < 0 else "Expense Paid on Behalf")
        elif (getattr(row, "orig_tx_type", None) or "").strip() == "Income" and fam_tx_type == "Expense Paid on Behalf":
            fam_tx_type = "Settlement Received"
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
        if util_match_import:
            if util_match_import.get("counterparty_account"):
                ft.counterparty_account = util_match_import["counterparty_account"]
            if util_match_import.get("cost_center"):
                ft._property_cost_center = util_match_import["cost_center"]
        ft.flags.ignore_permissions = True
        ft.insert()
        ft.submit()
        if util_match_import and util_match_import.get("kind") == "tneb" and util_match_import.get("reading_name"):
            _mark_tneb_reading_paid_in_map(company, util_match_import["reading_name"], ft.primary_journal_entry or ft.name)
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
        from family_erp.api.portal import _normalize_split_rows
        split_rows = json.loads(raw_splits) if isinstance(raw_splits, str) else raw_splits
        if isinstance(split_rows, list) and len(split_rows) > 0:
            main_side = "Dr" if (tx_type == "Income" or is_inflow_transfer) else "Cr"
            clean_splits = _normalize_split_rows(split_rows, main_side, amt, company=company)
            je = frappe.new_doc("Journal Entry")
            je.voucher_type = "Journal Entry"
            je.company = company
            je.posting_date = post_date
            je.user_remark = desc
            if ref_no:
                je.cheque_no = ref_no[:140]
                je.cheque_date = post_date
            if main_side == "Dr":
                je.append("accounts", {"account": target_account, "debit_in_account_currency": amt})
            else:
                je.append("accounts", {"account": target_account, "credit_in_account_currency": amt})
            for s in clean_splits:
                if s["dr_cr"] == "Dr":
                    je.append("accounts", {"account": s["account"], "debit_in_account_currency": s["amount"]})
                else:
                    je.append("accounts", {"account": s["account"], "credit_in_account_currency": s["amount"]})
            je.flags.ignore_permissions = True
            je.insert()
            je.submit()
            if tags:
                DocTags("Journal Entry").add(je.name, *tags)
            return "Journal Entry", je.name

    to_root_type = frappe.db.get_value("Account", counter_acc, "root_type")

    if (
        tx_type == "Expense"
        and to_root_type == "Expense"
        and not (util_match_import and util_match_import.get("cost_center"))
        and frappe.db.exists("DocType", "Quick Expense")
    ):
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
        if util_match_import and util_match_import.get("kind") == "tneb" and util_match_import.get("reading_name"):
            _mark_tneb_reading_paid_in_map(company, util_match_import["reading_name"], getattr(qe, "journal_entry", None) or qe.name)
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

    je.append("accounts", {"account": dr_acc, "debit_in_account_currency": amt, "credit_in_account_currency": 0, **({"cost_center": util_match_import["cost_center"]} if (util_match_import and util_match_import.get("cost_center") and frappe.db.get_value("Cost Center", util_match_import["cost_center"], "company") == company) else {})})
    je.append("accounts", {"account": cr_acc, "debit_in_account_currency": 0, "credit_in_account_currency": amt})
    je.flags.ignore_permissions = True
    je.insert()
    je.submit()
    if util_match_import and util_match_import.get("kind") == "tneb" and util_match_import.get("reading_name"):
        _mark_tneb_reading_paid_in_map(company, util_match_import["reading_name"], je.name)
    if tags:
        DocTags("Journal Entry").add(je.name, *tags)
    return "Journal Entry", je.name


def _unpack_eml_attachments(filename, content, _depth=0, _max_depth=2, _max_files=50, _budget=None):
    """Extract statement files (pdf/xlsx/xls/csv) from nested `.eml` (`message/rfc822`) attachments."""
    import email
    from email.header import decode_header

    raw = content.encode("utf-8") if isinstance(content, str) else bytes(content or b"")
    fn_clean = os.path.basename(str(filename or "").replace("\x00", "").replace("\r", "").replace("\n", "")).strip()
    if not fn_clean.lower().endswith(".eml"):
        return [{"filename": fn_clean, "content": raw}]
    if _depth >= _max_depth or not raw or len(raw) > MAX_ATTACHMENT_BYTES:
        return []
    if _budget is None:
        _budget = {"bytes": MAX_ATTACHMENT_BYTES * 2, "files": _max_files}

    def _safe_decode_header(val):
        parts = []
        for chunk, enc in decode_header(val or ""):
            if isinstance(chunk, bytes):
                try:
                    parts.append(chunk.decode(enc or "utf-8", "replace"))
                except (LookupError, UnicodeDecodeError):
                    parts.append(chunk.decode("utf-8", "replace"))
            else:
                parts.append(chunk)
        return os.path.basename("".join(parts).replace("\x00", "").replace("\r", "").replace("\n", "")).strip()

    out = []
    try:
        msg = email.message_from_bytes(raw)
        for part in msg.walk():
            if _budget["files"] <= 0 or _budget["bytes"] <= 0:
                break
            if part.is_multipart():
                continue
            p_fn = part.get_filename()
            if not p_fn:
                continue
            decoded_fn = _safe_decode_header(p_fn)
            if not decoded_fn:
                continue
            ext = os.path.splitext(decoded_fn)[1].lower()
            payload = part.get_payload(decode=True)
            if not payload or len(payload) > MAX_ATTACHMENT_BYTES or len(payload) > _budget["bytes"]:
                continue
            if ext == ".eml":
                out.extend(_unpack_eml_attachments(decoded_fn, payload, _depth=_depth + 1, _max_depth=_max_depth, _budget=_budget))
            elif ext in ALLOWED_STATEMENT_EXTS:
                _budget["bytes"] -= len(payload)
                _budget["files"] -= 1
                out.append({"filename": decoded_fn, "content": payload})
    except Exception:
        return []
    if not out and _depth == 0:
        return [{"filename": fn_clean, "content": raw}]
    return out


def _fetch_unread_statement_messages(email_account=None, include_attachments=True):
    if not email_account:
        settings = get_group_settings_for_company()
        email_account = getattr(settings, "statement_email_account", None)
    if not email_account:
        return []

    att_sql = ""
    if not include_attachments:
        att_sql = """AND NOT EXISTS (
                 SELECT 1 FROM `tabFile` f
                 WHERE f.attached_to_doctype = 'Communication'
                   AND f.attached_to_name = c.name
             )"""
    comms = frappe.db.sql(
        f"""SELECT c.name, c.message_id, c.sender, c.recipients, c.cc, c.subject, c.content, c.text_content, c.communication_date, c.creation
           FROM `tabCommunication` c
           WHERE c.communication_type = 'Communication'
             AND c.sent_or_received = 'Received'
             AND c.email_account = %s
             AND NOT EXISTS (
                 SELECT 1 FROM `tabEmail Statement Log` l
                 WHERE l.message_id = COALESCE(NULLIF(TRIM(BOTH '<>' FROM TRIM(c.message_id)), ''), c.name)
                    OR l.message_id LIKE CONCAT(COALESCE(NULLIF(TRIM(BOTH '<>' FROM TRIM(c.message_id)), ''), c.name), '::%%')
             )
             {att_sql}
           ORDER BY c.creation DESC
           LIMIT 500""",
        (email_account,),
        as_dict=True,
    )
    messages = []
    for c in comms:
        mid = (c.get("message_id") or "").strip().strip("<>").strip() or (c.get("name") or "").strip()
        if not mid or frappe.db.exists("Email Statement Log", {"message_id": mid}):
            continue

        attachments = []
        if include_attachments:
            files = frappe.get_all(
                "File",
                filters={"attached_to_doctype": "Communication", "attached_to_name": c["name"]},
                fields=["name", "file_name"],
            )
            seen_att = set()
            for f in files:
                try:
                    fdoc = frappe.get_doc("File", f["name"])
                    content = fdoc.get_content()
                    if isinstance(content, str):
                        content = content.encode("utf-8")
                    for item in _unpack_eml_attachments(f["file_name"], content):
                        sig = (item["filename"].lower(), hashlib.sha256(item["content"]).hexdigest())
                        if sig not in seen_att:
                            seen_att.add(sig)
                            attachments.append(item)
                except Exception:
                    frappe.log_error(frappe.get_traceback(), f"Failed reading attachment {f['name']}")

        body = c.get("text_content") or c.get("content") or ""
        messages.append({
            "message_id": mid,
            "received_on": _extract_forwarded_date(body) or c.get("communication_date") or c.get("creation"),
            "from_address": (c.get("sender") or "").strip(),
            "recipients": (c.get("recipients") or "").strip(),
            "cc": (c.get("cc") or "").strip(),
            "subject": (c.get("subject") or "").strip(),
            "body": body,
            "html_content": c.get("content") or "",
            "attachments": attachments,
        })
    return messages


from family_erp.tasks.parsers.indian_banks import (  # noqa: F401
    _AU_CC_DAY_AMT_RE,
    _AU_CC_MON_YR_DC_RE,
    _AXIS_CC_CARD_NO_RE,
    _AXIS_CC_TX_LINE_RE,
    _SC_CC_BILLDESK_LINE_RE,
    _SC_CC_CARD_NO_RE,
    _SC_CC_TX_LINE_RE,
    _DBS_CC_TX_LINE_RE,
    _CANARA_BANK_TX_LINE_RE,
    _HDFC_BANK_TX_LINE_RE,
    _HDFC_TX_LINE_RE,
    _KOTAK_CC_TX_LINE_RE,
    _SBI_CC_TX_LINE_RE,
    _extract_hdfc_cc_rows,
    _extract_sbi_cc_rows,
    _extract_au_cc_rows,
    _extract_axis_cc_rows,
    _extract_sc_cc_rows,
    _extract_dbs_cc_rows,
    _extract_kotak_cc_rows,
    _extract_hdfc_bank_rows,
    _extract_canara_bank_rows,
)


def _private_file_exists_on_disk(file_url):
    if not file_url or not str(file_url).startswith("/private/files/"):
        return False
    fname = os.path.basename(str(file_url))
    return bool(fname and os.path.exists(frappe.get_site_path("private", "files", fname)))


def cleanup_old_statement_pdfs(days=60, dry_run=0):
    """Delete PDF attachments for Imported/Ignored Email Statement Logs older than `days`.

    Preserves `file_hash`, `message_id`, and `staged_rows` for deduplication and audit history.
    PDFs can be re-fetched later from Gmail via `refetch_statement_pdf_from_email(log_name)`.
    """
    from frappe.utils import add_days, cint, now_datetime

    retention_days = max(1, cint(days or 60))
    is_dry_run = bool(cint(dry_run))
    cutoff = add_days(now_datetime(), -retention_days)

    logs = frappe.db.sql(
        """SELECT name, message_id, company, status, attachment_file, received_on, creation
           FROM `tabEmail Statement Log`
           WHERE status IN ('Imported', 'Ignored')
             AND COALESCE(received_on, creation) < %s
             AND IFNULL(attachment_file, '') != ''
             AND LOWER(attachment_file) LIKE '%%.pdf'
           ORDER BY COALESCE(received_on, creation) ASC""",
        (cutoff,),
        as_dict=True,
    )

    deleted_files = 0
    cleared_logs = 0
    bytes_freed = 0
    seen_file_names = set()
    sample_files = []

    for log in logs:
        target_files = {}
        # 1. File records attached directly to the Email Statement Log
        for f in frappe.get_all(
            "File",
            filters={
                "attached_to_doctype": "Email Statement Log",
                "attached_to_name": log.name,
                "file_url": log.attachment_file,
            },
            fields=["name", "file_name", "file_url", "file_size"],
        ):
            target_files[f.name] = f

        # 2. Fallback: File matching attachment_file URL if unlinked or attached to Communication
        for f in frappe.get_all(
            "File",
            filters={"file_url": log.attachment_file},
            fields=["name", "file_name", "file_url", "file_size", "attached_to_doctype"],
        ):
            if f.attached_to_doctype in (None, "", "Email Statement Log", "Communication"):
                target_files[f.name] = f

        # 3. Duplicate PDF attachments on the matching Communication
        mid = (log.message_id or "").strip().split("::", 1)[0].strip()
        if mid:
            inbox_name = get_company_inbox_name(log.company) if log.company else None
            comm_filters = {"message_id": ["in", [mid, f"<{mid}>"]], "sent_or_received": "Received"}
            if inbox_name:
                comm_filters["email_account"] = inbox_name
            comm_name = frappe.db.get_value("Communication", comm_filters, "name")
            if comm_name:
                for f in frappe.get_all(
                    "File",
                    filters={
                        "attached_to_doctype": "Communication",
                        "attached_to_name": comm_name,
                    },
                    fields=["name", "file_name", "file_url", "file_size"],
                ):
                    if (f.file_name or f.file_url or "").lower().endswith(".pdf"):
                        target_files[f.name] = f

        for fname, fdoc in target_files.items():
            if fname in seen_file_names:
                continue
            seen_file_names.add(fname)
            fsize = cint(fdoc.get("file_size") or 0)
            if len(sample_files) < 20:
                sample_files.append({
                    "log": log.name,
                    "file": fname,
                    "file_name": fdoc.get("file_name") or "",
                    "file_size": fsize,
                })
            if not is_dry_run:
                try:
                    frappe.delete_doc("File", fname, ignore_permissions=True)
                except frappe.DoesNotExistError:
                    pass
                except FileNotFoundError:
                    pass
            deleted_files += 1
            bytes_freed += fsize

        if not is_dry_run:
            frappe.db.set_value(
                "Email Statement Log",
                log.name,
                "attachment_file",
                "",
                update_modified=False,
            )
        cleared_logs += 1

    if not is_dry_run and (deleted_files or cleared_logs):
        frappe.db.commit()
        frappe.logger("family_erp").info(
            f"cleanup_old_statement_pdfs: cleared {cleared_logs} logs, deleted {deleted_files} PDF files ({bytes_freed} bytes) older than {retention_days} days"
        )

    return {
        "dry_run": is_dry_run,
        "days": retention_days,
        "cutoff": str(cutoff),
        "logs_matched": len(logs),
        "logs_cleared": cleared_logs,
        "files_deleted": deleted_files,
        "bytes_freed": bytes_freed,
        "sample_files": sample_files,
    }


def _resolve_email_account_for_log(log_doc):
    candidates = []
    if log_doc.company:
        candidates.append(get_company_inbox_name(log_doc.company))
        settings = get_group_settings_for_company(log_doc.company)
        configured = getattr(settings, "statement_email_account", None) if settings else None
        if configured and configured not in candidates:
            candidates.append(configured)
    for ea_name in candidates:
        if ea_name and frappe.db.exists("Email Account", ea_name):
            return frappe.get_doc("Email Account", ea_name)
    return None


def _extract_pdf_attachments_from_email_bytes(raw_bytes):
    import email
    from email.header import decode_header

    msg = email.message_from_bytes(raw_bytes)
    attachments = []
    seen = set()

    for part in msg.walk():
        if part.is_multipart():
            continue
        raw_fn = part.get_filename() or ""
        if raw_fn:
            parts = []
            for p, enc in decode_header(raw_fn):
                parts.append(p.decode(enc or "utf-8", errors="replace") if isinstance(p, bytes) else p)
            filename = "".join(parts).strip()
        else:
            filename = ""
        ctype = (part.get_content_type() or "").lower()
        if not filename and ctype != "message/rfc822" and ctype != "application/pdf":
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        if len(payload) > MAX_ATTACHMENT_BYTES:
            continue
        if not filename and ctype == "application/pdf":
            filename = "statement.pdf"
        if not filename and ctype == "message/rfc822":
            filename = "forwarded.eml"
        for item in _unpack_eml_attachments(filename, payload):
            if not (item["filename"] or "").lower().endswith(".pdf"):
                continue
            if len(item["content"]) > MAX_ATTACHMENT_BYTES:
                continue
            digest = hashlib.sha256(item["content"]).hexdigest()
            if digest not in seen:
                seen.add(digest)
                attachments.append({
                    "filename": item["filename"],
                    "content": item["content"],
                    "sha256": digest,
                })
    return attachments


def refetch_statement_pdf_from_email(log_name):
    """Re-fetch a pruned PDF statement attachment from Gmail IMAP (read-only) by Message-ID."""
    import imaplib

    if not log_name or not frappe.db.exists("Email Statement Log", log_name):
        frappe.throw(frappe._("Email Statement Log not found."), frappe.DoesNotExistError)

    log_doc = frappe.get_doc("Email Statement Log", log_name)
    if log_doc.attachment_file and _private_file_exists_on_disk(log_doc.attachment_file):
        return {
            "ok": True,
            "already_present": True,
            "log_name": log_doc.name,
            "file_url": log_doc.attachment_file,
        }

    raw_mid = (log_doc.message_id or "").strip().split("::", 1)[0].strip()
    clean_mid = re.sub(r'[\r\n"]', "", raw_mid).strip()
    if not clean_mid or "@" not in clean_mid:
        frappe.throw(frappe._("This statement log does not have a valid email Message-ID to re-fetch from."))

    acc = _resolve_email_account_for_log(log_doc)
    if not acc:
        frappe.throw(frappe._("No IMAP Email Account found for this statement log's company."))
    password = acc.get_password("password", raise_exception=False)
    if not password or not acc.email_server or not acc.email_id:
        frappe.throw(frappe._("Email Account '{0}' is missing IMAP credentials.").format(acc.name))

    port = int(acc.incoming_port or (993 if acc.use_ssl else 143))
    conn = None
    raw_email_bytes = None
    try:
        conn = imaplib.IMAP4_SSL(acc.email_server, port) if acc.use_ssl else imaplib.IMAP4(acc.email_server, port)
        conn.login(acc.email_id, password)
        conn.select("INBOX", readonly=True)

        bare_mid = clean_mid.strip("<>")
        matched_ids = []
        for candidate in (f"<{bare_mid}>", bare_mid):
            typ, data = conn.search(None, "HEADER", "Message-ID", f'"{candidate}"')
            if typ == "OK" and data and data[0]:
                matched_ids = data[0].split()
                break

        if not matched_ids:
            frappe.throw(frappe._("Original email with Message-ID '{0}' was not found in INBOX.").format(bare_mid))

        typ, msg_data = conn.fetch(matched_ids[-1], "(BODY.PEEK[])")
        if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
            frappe.throw(frappe._("Failed to download original email body from IMAP."))
        raw_email_bytes = msg_data[0][1]
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass

    pdf_attachments = _extract_pdf_attachments_from_email_bytes(raw_email_bytes)
    if not pdf_attachments:
        frappe.throw(frappe._("Original email was found, but contains no PDF attachment."))

    chosen = None
    stored_hash = (log_doc.file_hash or "").strip().lower()
    if stored_hash:
        chosen = next((a for a in pdf_attachments if a["sha256"] == stored_hash), None)
    if not chosen and log_doc.statement_rule and frappe.db.exists("Statement Email Rule", log_doc.statement_rule):
        rule = frappe.get_doc("Statement Email Rule", log_doc.statement_rule)
        chosen = _pick_matching_attachment(pdf_attachments, rule)
    if not chosen:
        chosen = pdf_attachments[0]

    fdoc = frappe.get_doc({
        "doctype": "File",
        "file_name": chosen["filename"],
        "is_private": 1,
        "content": chosen["content"],
        "attached_to_doctype": "Email Statement Log",
        "attached_to_name": log_doc.name,
    }).insert(ignore_permissions=True)

    updates = {"attachment_file": fdoc.file_url}
    if not stored_hash:
        updates["file_hash"] = chosen["sha256"]
    frappe.db.set_value("Email Statement Log", log_doc.name, updates, update_modified=False)
    frappe.db.commit()

    return {
        "ok": True,
        "already_present": False,
        "log_name": log_doc.name,
        "file_name": fdoc.file_name,
        "file_url": fdoc.file_url,
        "file_size": len(chosen["content"]),
    }
