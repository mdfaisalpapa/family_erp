frappe.ui.form.on("Planned Transaction", {
    refresh(frm) {
        if (!frm.is_new() && frm.doc.status === "Planned" && !frm.doc.linked_journal_entry) {
            frm.add_custom_button(__("Mark as Paid / Create JV"), () => {
                const d = new frappe.ui.Dialog({
                    title: __("Record Payment"),
                    fields: [
                        {
                            fieldname: "payment_account",
                            fieldtype: "Link",
                            label: __("Payment Account"),
                            options: "Account",
                            reqd: 1,
                            default: frm.doc.preferred_payment_account || "",
                            get_query: () => ({
                                filters: {
                                    company: frm.doc.company,
                                    is_group: 0,
                                },
                            }),
                        },
                        {
                            fieldname: "posting_date",
                            fieldtype: "Date",
                            label: __("Posting Date"),
                            reqd: 1,
                            default: frappe.datetime.get_today(),
                        },
                    ],
                    primary_action_label: __("Create & Submit JV"),
                    primary_action(values) {
                        frm.call({
                            method: "create_journal_entry",
                            doc: frm.doc,
                            args: values,
                            freeze: true,
                            callback(r) {
                                if (r.message) {
                                    d.hide();
                                    frappe.show_alert({
                                        message: __("Created Journal Entry {0}", [r.message]),
                                        indicator: "green",
                                    });
                                    frm.reload_doc();
                                }
                            },
                        });
                    },
                });
                d.show();
            });
        }
    },
});
