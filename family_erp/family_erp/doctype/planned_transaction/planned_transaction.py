import frappe
from frappe.model.document import Document
from frappe.utils import flt, today


class PlannedTransaction(Document):
    def validate(self):
        if flt(self.amount) <= 0:
            frappe.throw("Amount must be greater than zero.")

    @frappe.whitelist()
    def create_journal_entry(self, payment_account: str, posting_date: str | None = None):
        if self.linked_journal_entry:
            frappe.throw(f"Already linked to Journal Entry {self.linked_journal_entry}.")
        if not payment_account:
            frappe.throw("Payment Account is required.")

        post_dt = posting_date or today()
        amt = flt(self.amount)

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
