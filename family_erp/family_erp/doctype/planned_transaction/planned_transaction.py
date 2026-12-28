import frappe
from frappe.model.document import Document
from frappe.utils import flt, today


class PlannedTransaction(Document):
    def validate(self):
        if flt(self.amount) <= 0:
            frappe.throw("Amount must be greater than zero.")

    @frappe.whitelist()
    def create_journal_entry(self, payment_account: str, posting_date: str | None = None):
        self.check_permission("write")
        locked = frappe.db.sql(
            """SELECT status, linked_journal_entry
               FROM `tabPlanned Transaction`
               WHERE name = %s FOR UPDATE""",
            (self.name,),
            as_dict=True,
        )
        if not locked:
            frappe.throw(f"Planned Transaction {self.name} does not exist.")
        if locked[0].get("linked_journal_entry"):
            frappe.throw(f"Already linked to Journal Entry {locked[0]['linked_journal_entry']}.")
        if locked[0].get("status") == "Paid":
            frappe.throw(f"Planned Transaction {self.name} is already marked as Paid.")
        amt = flt(self.amount)
        if amt <= 0:
            frappe.throw("Amount must be greater than zero.")
        if not payment_account:
            frappe.throw("Payment Account is required.")
        pay_meta = frappe.db.get_value("Account", payment_account, ["company", "is_group"], as_dict=True)
        if not pay_meta or pay_meta.company != self.company or pay_meta.is_group:
            frappe.throw("Payment Account must be a non-group account belonging to this company.")
        tgt_meta = frappe.db.get_value("Account", self.target_account, ["company", "is_group"], as_dict=True)
        if not tgt_meta or tgt_meta.company != self.company or tgt_meta.is_group:
            frappe.throw("Target Account must be a non-group account belonging to this company.")

        post_dt = posting_date or today()

        if self.transaction_type == "Income":
            accounts = [
                {"account": payment_account, "debit_in_account_currency": amt, "credit_in_account_currency": 0.0},
                {"account": self.target_account, "debit_in_account_currency": 0.0, "credit_in_account_currency": amt},
            ]
        else:
            accounts = [
                {"account": self.target_account, "debit_in_account_currency": amt, "credit_in_account_currency": 0.0},
                {"account": payment_account, "debit_in_account_currency": 0.0, "credit_in_account_currency": amt},
            ]

        jv = frappe.get_doc({
            "doctype": "Journal Entry",
            "voucher_type": "Journal Entry",
            "company": self.company,
            "posting_date": post_dt,
            "user_remark": f"{self.title} (Planned Transaction: {self.name})",
            "accounts": accounts,
        })
        jv.insert()
        jv.submit()

        self.status = "Paid"
        self.paid_date = post_dt
        self.linked_journal_entry = jv.name
        self.save()
        return jv.name
